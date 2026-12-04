"""SQLite versioned SQL migration runner."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

from pdf_doc_manager.config import detect_resource_root

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def resolve_migrations_dir(migrations_dir: Path | None = None) -> Path:
    """Resolve SQL migrations directory across source and PyInstaller frozen builds."""
    if migrations_dir is not None:
        return migrations_dir
    if DEFAULT_MIGRATIONS_DIR.is_dir():
        return DEFAULT_MIGRATIONS_DIR
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = (
            Path(meipass).resolve()
            / "pdf_doc_manager"
            / "infrastructure"
            / "db"
            / "migrations"
        )
        if bundled.is_dir():
            return bundled
    resource_mig = detect_resource_root() / "migrations"
    if resource_mig.is_dir():
        return resource_mig
    return DEFAULT_MIGRATIONS_DIR


class MigrationRunner:
    """Applies ordered *.sql migration scripts idempotently inside transactions."""

    def __init__(self, migrations_dir: Path | None = None) -> None:
        self.migrations_dir = resolve_migrations_dir(migrations_dir)

    def ensure_migrations_table(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            )
            """
        )

    def get_applied_versions(self, conn: sqlite3.Connection) -> set[str]:
        self.ensure_migrations_table(conn)
        rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
        return {str(row[0]) for row in rows}

    def discover_migrations(self) -> list[tuple[str, str, Path]]:
        if not self.migrations_dir.exists():
            return []
        files = sorted(self.migrations_dir.glob("*.sql"), key=lambda p: p.name)
        discovered: list[tuple[str, str, Path]] = []
        for sql_file in files:
            version = sql_file.stem.split("_", 1)[0]
            discovered.append((version, sql_file.name, sql_file))
        return discovered

    def apply_pending(self, conn: sqlite3.Connection) -> list[str]:
        """Apply all pending SQL migrations and return applied version IDs."""
        self.ensure_migrations_table(conn)
        applied = self.get_applied_versions(conn)
        newly_applied: list[str] = []

        for version, filename, sql_path in self.discover_migrations():
            if version in applied:
                continue

            sql_script = sql_path.read_text(encoding="utf-8")
            with conn:
                conn.executescript(sql_script)
                conn.execute(
                    "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                    (version, filename),
                )
            newly_applied.append(version)

        return newly_applied
