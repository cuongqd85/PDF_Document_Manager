"""SQLite repository for managed projects and project aliases."""

from __future__ import annotations

import sqlite3

from pdf_doc_manager.domain.models import Project, ProjectAlias
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("db.project_repo")


class ProjectRepository:
    """Persistence operations for projects and project matching aliases."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_project(row: sqlite3.Row) -> Project:
        return Project(
            id=int(row["id"]),
            code=str(row["code"]),
            name=str(row["name"]),
            description=row["description"],
            status=str(row["status"]),
            color_hex=row["color_hex"],
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _row_to_alias(row: sqlite3.Row) -> ProjectAlias:
        return ProjectAlias(
            id=int(row["id"]),
            project_id=int(row["project_id"]),
            alias_text=str(row["alias_text"]),
            alias_normalized=str(row["alias_normalized"]),
            match_source=str(row["match_source"]),
            priority=int(row["priority"]),
        )

    def get_by_id(self, project_id: int) -> Project | None:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?",
                (project_id,),
            ).fetchone()
            return self._row_to_project(row) if row else None

    def get_by_code(self, code: str) -> Project | None:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE code = ?",
                (code,),
            ).fetchone()
            return self._row_to_project(row) if row else None

    def list_projects(self, status: str | None = None) -> list[Project]:
        with self.db.read_connection() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM projects WHERE status = ? ORDER BY code",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM projects ORDER BY code"
                ).fetchall()
            return [self._row_to_project(r) for r in rows]

    def upsert_project(self, project: Project) -> int:
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM projects WHERE code = ?",
                (project.code,),
            ).fetchone()
            if existing is None:
                cursor = conn.execute(
                    """
                    INSERT INTO projects (code, name, description, status, color_hex)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        project.code,
                        project.name,
                        project.description,
                        project.status,
                        project.color_hex,
                    ),
                )
                project_id = int(cursor.lastrowid)
                project.id = project_id
                logger.info("Đã tạo dự án mới #%d (%s)", project_id, project.code)
                return project_id

            project_id = int(existing["id"])
            conn.execute(
                """
                UPDATE projects
                SET name = ?, description = ?, status = ?, color_hex = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (
                    project.name,
                    project.description,
                    project.status,
                    project.color_hex,
                    project_id,
                ),
            )
            project.id = project_id
            return project_id

    def delete_project(self, project_id: int) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))

    def add_alias(self, alias: ProjectAlias) -> int:
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO project_aliases (
                    project_id, alias_text, alias_normalized, match_source, priority
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    alias.project_id,
                    alias.alias_text,
                    alias.alias_normalized,
                    alias.match_source,
                    alias.priority,
                ),
            )
            alias_id = int(cursor.lastrowid)
            alias.id = alias_id
            return alias_id

    def list_aliases(self, project_id: int) -> list[ProjectAlias]:
        with self.db.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM project_aliases
                WHERE project_id = ?
                ORDER BY priority ASC, id ASC
                """,
                (project_id,),
            ).fetchall()
            return [self._row_to_alias(r) for r in rows]
