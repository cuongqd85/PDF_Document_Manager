"""SQLite repository for watched folders."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from pdf_doc_manager.domain.models import WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("db.folder_repo")


def _normalize_folder_path(path_value: str) -> str:
    return str(Path(path_value).expanduser().resolve())


class FolderRepository:
    """Persistence operations for monitored root directories."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> WatchedFolder:
        return WatchedFolder(
            id=int(row["id"]),
            path=str(row["path"]),
            display_name=row["display_name"],
            default_project_id=row["default_project_id"],
            is_active=bool(row["is_active"]),
            watch_realtime=bool(row["watch_realtime"]),
            is_google_drive=bool(row["is_google_drive"]),
            google_drive_mode=str(row["google_drive_mode"]),
            exclude_patterns=json.loads(row["exclude_patterns_json"] or "[]"),
            last_scanned_at=row["last_scanned_at"],
            created_at=str(row["created_at"]),
        )

    def get_by_id(self, folder_id: int) -> WatchedFolder | None:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM watched_folders WHERE id = ?",
                (folder_id,),
            ).fetchone()
            return self._row_to_model(row) if row else None

    def get_by_path(self, folder_path: str) -> WatchedFolder | None:
        normalized = _normalize_folder_path(folder_path)
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM watched_folders WHERE path = ?",
                (normalized,),
            ).fetchone()
            return self._row_to_model(row) if row else None

    def list_active_folders(self) -> list[WatchedFolder]:
        with self.db.read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM watched_folders WHERE is_active = 1 ORDER BY id"
            ).fetchall()
            return [self._row_to_model(r) for r in rows]

    def list_all(self) -> list[WatchedFolder]:
        with self.db.read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM watched_folders ORDER BY id"
            ).fetchall()
            return [self._row_to_model(r) for r in rows]

    def add_folder(self, folder: WatchedFolder) -> int:
        normalized = _normalize_folder_path(folder.path)
        display_name = folder.display_name or Path(normalized).name or normalized
        try:
            with self.db.transaction() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO watched_folders (
                        path, display_name, default_project_id, is_active,
                        watch_realtime, is_google_drive, google_drive_mode,
                        exclude_patterns_json, last_scanned_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        normalized,
                        display_name,
                        folder.default_project_id,
                        int(folder.is_active),
                        int(folder.watch_realtime),
                        int(folder.is_google_drive),
                        folder.google_drive_mode,
                        json.dumps(folder.exclude_patterns, ensure_ascii=False),
                        folder.last_scanned_at,
                    ),
                )
                folder_id = int(cursor.lastrowid)
                folder.id = folder_id
                folder.path = normalized
                folder.display_name = display_name
                logger.info("Đã thêm thư mục quét #%d: %s", folder_id, normalized)
                return folder_id
        except sqlite3.IntegrityError as exc:
            logger.error("Lỗi thêm thư mục quét '%s': %s", normalized, exc)
            raise

    def ensure_folder(self, folder: WatchedFolder) -> WatchedFolder:
        """Return existing folder by normalized path or insert a new one."""
        existing = self.get_by_path(folder.path)
        if existing is not None:
            return existing
        self.add_folder(folder)
        return self.get_by_path(folder.path) or folder

    def update_folder(self, folder: WatchedFolder) -> None:
        if folder.id is None:
            raise ValueError("WatchedFolder.id không được rỗng khi cập nhật.")
        normalized = _normalize_folder_path(folder.path)
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE watched_folders
                SET path = ?, display_name = ?, default_project_id = ?,
                    is_active = ?, watch_realtime = ?, is_google_drive = ?,
                    google_drive_mode = ?, exclude_patterns_json = ?,
                    last_scanned_at = ?
                WHERE id = ?
                """,
                (
                    normalized,
                    folder.display_name,
                    folder.default_project_id,
                    int(folder.is_active),
                    int(folder.watch_realtime),
                    int(folder.is_google_drive),
                    folder.google_drive_mode,
                    json.dumps(folder.exclude_patterns, ensure_ascii=False),
                    folder.last_scanned_at,
                    folder.id,
                ),
            )

    def mark_scanned(self, folder_id: int, scanned_at: str) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE watched_folders SET last_scanned_at = ? WHERE id = ?",
                (scanned_at, folder_id),
            )

    def remove_folder(self, folder_id: int) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM watched_folders WHERE id = ?", (folder_id,))
        logger.info("Đã xóa thư mục quét #%d khỏi danh sách theo dõi.", folder_id)
