"""SQLite repository for scan jobs and per-file scan items."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from pdf_doc_manager.domain.enums import FileSyncState, ScanItemAction, ScanJobStatus
from pdf_doc_manager.domain.models import (
    ScanJobItemRecord,
    ScanJobRecord,
    compute_job_duration_ms,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobRepository:
    """Persistence operations for scan_jobs and scan_job_items."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> ScanJobRecord:
        keys = row.keys()
        raw_dur = row["duration_ms"] if "duration_ms" in keys else None
        return ScanJobRecord(
            id=int(row["id"]),
            folder_id=row["folder_id"],
            trigger_type=str(row["trigger_type"]),
            status=ScanJobStatus(str(row["status"])),
            total_files=int(row["total_files"]),
            processed_files=int(row["processed_files"]),
            skipped_files=int(row["skipped_files"]),
            new_files=int(row["new_files"]),
            updated_files=int(row["updated_files"]),
            duplicate_files=int(row["duplicate_files"]),
            online_only_files=int(row["online_only_files"]),
            syncing_files=int(row["syncing_files"]),
            locked_files=int(row["locked_files"]),
            missing_files=int(row["missing_files"]),
            error_files=int(row["error_files"]),
            last_processed_path=row["last_processed_path"],
            error_message=row["error_message"],
            started_at=str(row["started_at"]),
            finished_at=row["finished_at"],
            duration_ms=int(raw_dur) if raw_dur is not None else None,
        )

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> ScanJobItemRecord:
        return ScanJobItemRecord(
            id=int(row["id"]),
            job_id=int(row["job_id"]),
            file_path=str(row["file_path"]),
            file_sync_state=FileSyncState(str(row["file_sync_state"])),
            action=ScanItemAction(str(row["action"])),
            error_code=row["error_code"],
            error_message=row["error_message"],
            duration_ms=row["duration_ms"],
            created_at=str(row["created_at"]),
        )

    def create_job(self, job: ScanJobRecord) -> int:
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO scan_jobs (
                    folder_id, trigger_type, status, total_files,
                    processed_files, skipped_files, new_files, updated_files,
                    duplicate_files, online_only_files, syncing_files,
                    locked_files, missing_files, error_files,
                    last_processed_path, error_message, started_at, finished_at,
                    duration_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.folder_id,
                    job.trigger_type,
                    job.status.value,
                    job.total_files,
                    job.processed_files,
                    job.skipped_files,
                    job.new_files,
                    job.updated_files,
                    job.duplicate_files,
                    job.online_only_files,
                    job.syncing_files,
                    job.locked_files,
                    job.missing_files,
                    job.error_files,
                    job.last_processed_path,
                    job.error_message,
                    job.started_at,
                    job.finished_at,
                    job.duration_ms,
                ),
            )
            job_id = int(cursor.lastrowid)
            job.id = job_id
            return job_id

    def get_job(self, job_id: int) -> ScanJobRecord | None:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM scan_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            return self._row_to_job(row) if row else None

    def list_jobs(
        self,
        folder_id: int | None = None,
        limit: int = 50,
        *,
        folder_ids: list[int] | tuple[int, ...] | None = None,
    ) -> list[ScanJobRecord]:
        with self.db.read_connection() as conn:
            clean_fids = (
                [int(fid) for fid in dict.fromkeys(folder_ids) if fid is not None]
                if folder_ids
                else ([int(folder_id)] if folder_id is not None else [])
            )
            if clean_fids:
                placeholders = ", ".join("?" for _ in clean_fids)
                rows = conn.execute(
                    f"SELECT * FROM scan_jobs WHERE folder_id IN ({placeholders}) ORDER BY id DESC LIMIT ?",
                    [*clean_fids, limit],
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM scan_jobs ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_job(r) for r in rows]

    def update_job(self, job: ScanJobRecord) -> None:
        if job.id is None:
            raise ValueError("ScanJobRecord.id không được rỗng khi cập nhật.")
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE scan_jobs
                SET status = ?, total_files = ?, processed_files = ?,
                    skipped_files = ?, new_files = ?, updated_files = ?,
                    duplicate_files = ?, online_only_files = ?, syncing_files = ?,
                    locked_files = ?, missing_files = ?, error_files = ?,
                    last_processed_path = ?, error_message = ?, finished_at = ?,
                    duration_ms = ?
                WHERE id = ?
                """,
                (
                    job.status.value,
                    job.total_files,
                    job.processed_files,
                    job.skipped_files,
                    job.new_files,
                    job.updated_files,
                    job.duplicate_files,
                    job.online_only_files,
                    job.syncing_files,
                    job.locked_files,
                    job.missing_files,
                    job.error_files,
                    job.last_processed_path,
                    job.error_message,
                    job.finished_at,
                    job.duration_ms,
                    job.id,
                ),
            )

    def finish_job(
        self,
        job: ScanJobRecord,
        status: ScanJobStatus = ScanJobStatus.COMPLETED,
        error_message: str | None = None,
    ) -> None:
        job.status = status
        job.finished_at = _utc_now_iso()
        if job.duration_ms is None:
            job.duration_ms = compute_job_duration_ms(job)
        if error_message is not None:
            job.error_message = error_message
        self.update_job(job)

    def add_item(self, item: ScanJobItemRecord) -> int:
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO scan_job_items (
                    job_id, file_path, file_sync_state, action,
                    error_code, error_message, duration_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.job_id,
                    item.file_path,
                    item.file_sync_state.value,
                    item.action.value,
                    item.error_code,
                    item.error_message,
                    item.duration_ms,
                ),
            )
            item_id = int(cursor.lastrowid)
            item.id = item_id
            return item_id

    def add_items_and_update_job(
        self,
        items: list[ScanJobItemRecord],
        job: ScanJobRecord,
    ) -> None:
        """Persist multiple scan job items and update scan_jobs counters in one transaction."""
        if job.id is None:
            raise ValueError("ScanJobRecord.id không được rỗng khi cập nhật.")
        with self.db.transaction() as conn:
            for item in items:
                cursor = conn.execute(
                    """
                    INSERT INTO scan_job_items (
                        job_id, file_path, file_sync_state, action,
                        error_code, error_message, duration_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.job_id,
                        item.file_path,
                        item.file_sync_state.value,
                        item.action.value,
                        item.error_code,
                        item.error_message,
                        item.duration_ms,
                    ),
                )
                item.id = int(cursor.lastrowid)
            conn.execute(
                """
                UPDATE scan_jobs
                SET status = ?, total_files = ?, processed_files = ?,
                    skipped_files = ?, new_files = ?, updated_files = ?,
                    duplicate_files = ?, online_only_files = ?, syncing_files = ?,
                    locked_files = ?, missing_files = ?, error_files = ?,
                    last_processed_path = ?, error_message = ?, finished_at = ?,
                    duration_ms = ?
                WHERE id = ?
                """,
                (
                    job.status.value,
                    job.total_files,
                    job.processed_files,
                    job.skipped_files,
                    job.new_files,
                    job.updated_files,
                    job.duplicate_files,
                    job.online_only_files,
                    job.syncing_files,
                    job.locked_files,
                    job.missing_files,
                    job.error_files,
                    job.last_processed_path,
                    job.error_message,
                    job.finished_at,
                    job.duration_ms,
                    job.id,
                ),
            )

    def list_items(self, job_id: int) -> list[ScanJobItemRecord]:
        with self.db.read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM scan_job_items WHERE job_id = ? ORDER BY id ASC",
                (job_id,),
            ).fetchall()
            return [self._row_to_item(r) for r in rows]

    def get_processed_paths(self, job_id: int) -> set[str]:
        """Return file_paths already recorded in scan_job_items for job resumption."""
        with self.db.read_connection() as conn:
            rows = conn.execute(
                "SELECT file_path FROM scan_job_items WHERE job_id = ?",
                (job_id,),
            ).fetchall()
            return {str(r["file_path"]) for r in rows}
