"""SQLite repository for field and document audit logs."""

from __future__ import annotations

import sqlite3

from pdf_doc_manager.domain.enums import AuditActionType
from pdf_doc_manager.domain.models import AuditLogEntry
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager


class AuditRepository:
    """Persistence operations for document_audit_logs."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> AuditLogEntry:
        return AuditLogEntry(
            id=int(row["id"]),
            document_id=int(row["document_id"]),
            field_name=str(row["field_name"]),
            action_type=AuditActionType(str(row["action_type"])),
            old_value=row["old_value"],
            new_value=row["new_value"],
            changed_by=str(row["changed_by"]),
            reason=row["reason"],
            created_at=str(row["created_at"]),
        )

    def record(self, entry: AuditLogEntry) -> int:
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO document_audit_logs (
                    document_id, field_name, action_type,
                    old_value, new_value, changed_by, reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.document_id,
                    entry.field_name,
                    entry.action_type.value,
                    entry.old_value,
                    entry.new_value,
                    entry.changed_by,
                    entry.reason,
                ),
            )
            entry_id = int(cursor.lastrowid)
            entry.id = entry_id
            return entry_id

    def list_file_name_changes(self, limit: int = 5000) -> list[AuditLogEntry]:
        """Return the most recent `file_name` EDIT audit rows (newest first) for rename history/undo."""
        safe_limit = max(1, min(50000, int(limit)))
        with self.db.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM document_audit_logs
                WHERE field_name = 'file_name' AND action_type = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (AuditActionType.EDIT.value, safe_limit),
            ).fetchall()
            return [self._row_to_entry(r) for r in rows]

    def list_for_document(self, document_id: int) -> list[AuditLogEntry]:
        with self.db.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM document_audit_logs
                WHERE document_id = ?
                ORDER BY id ASC
                """,
                (document_id,),
            ).fetchall()
            return [self._row_to_entry(r) for r in rows]
