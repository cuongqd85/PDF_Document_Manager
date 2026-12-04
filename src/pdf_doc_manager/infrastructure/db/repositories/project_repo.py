"""SQLite repository for managed projects and project aliases."""

from __future__ import annotations

import json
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
        keys = set(row.keys())
        return Project(
            id=int(row["id"]),
            code=str(row["code"]),
            name=str(row["name"]),
            description=row["description"],
            status=str(row["status"]),
            color_hex=row["color_hex"],
            keywords=json.loads(row["keywords_json"] or "[]") if "keywords_json" in keys else [],
            contract_prefixes=(
                json.loads(row["contract_prefixes_json"] or "[]")
                if "contract_prefixes_json" in keys
                else []
            ),
            root_archive_folder=(
                str(row["root_archive_folder"]).strip() or None
                if ("root_archive_folder" in keys and row["root_archive_folder"])
                else None
            ),
            auto_filing_enabled=bool(row["auto_filing_enabled"])
            if "auto_filing_enabled" in keys
            else False,
            confidence_threshold=float(row["confidence_threshold"])
            if ("confidence_threshold" in keys and row["confidence_threshold"] is not None)
            else 0.80,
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
        kws_json = json.dumps([str(k).strip() for k in (project.keywords or []) if str(k).strip()], ensure_ascii=False)
        cp_json = json.dumps([str(c).strip() for c in (project.contract_prefixes or []) if str(c).strip()], ensure_ascii=False)
        root_arch = (project.root_archive_folder or "").strip() or None
        auto_file = int(bool(project.auto_filing_enabled))
        conf_thr = max(0.0, min(1.0, float(project.confidence_threshold if project.confidence_threshold is not None else 0.80)))
        with self.db.transaction() as conn:
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(projects)").fetchall()
            }
            has_v130 = "root_archive_folder" in cols
            existing = conn.execute(
                "SELECT id FROM projects WHERE code = ?",
                (project.code,),
            ).fetchone()
            if existing is None:
                if has_v130:
                    cursor = conn.execute(
                        """
                        INSERT INTO projects (
                            code, name, description, status, color_hex,
                            keywords_json, contract_prefixes_json,
                            root_archive_folder, auto_filing_enabled, confidence_threshold
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            project.code,
                            project.name,
                            project.description,
                            project.status,
                            project.color_hex,
                            kws_json,
                            cp_json,
                            root_arch,
                            auto_file,
                            conf_thr,
                        ),
                    )
                else:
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
            if has_v130:
                conn.execute(
                    """
                    UPDATE projects
                    SET name = ?, description = ?, status = ?, color_hex = ?,
                        keywords_json = ?, contract_prefixes_json = ?,
                        root_archive_folder = ?, auto_filing_enabled = ?,
                        confidence_threshold = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (
                        project.name,
                        project.description,
                        project.status,
                        project.color_hex,
                        kws_json,
                        cp_json,
                        root_arch,
                        auto_file,
                        conf_thr,
                        project_id,
                    ),
                )
            else:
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
