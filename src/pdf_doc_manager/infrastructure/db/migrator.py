"""SQLite versioned SQL migration runner with automatic pre-migration WAL-safe backups."""

from __future__ import annotations

import logging
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from pdf_doc_manager.config import detect_resource_root
from pdf_doc_manager.constants import APP_VERSION, PRE_MIGRATION_BACKUP_RETENTION

logger = logging.getLogger("pdf_doc_manager.db.migrator")

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def resolve_backups_dir_for_db(db_path: Path) -> Path:
    """Resolve `backups/` next to `data/` (e.g. `portable_data/backups/`) or beside `db_path`."""
    resolved = db_path.expanduser().resolve()
    if resolved.parent.name.lower() == "data":
        return resolved.parent.parent / "backups"
    return resolved.parent / "backups"


def prune_pre_migration_backups(
    backups_dir: Path,
    *,
    keep: int = PRE_MIGRATION_BACKUP_RETENTION,
) -> list[Path]:
    """Keep only the newest `keep` `documents_pre_v*.db` files in `backups_dir`; return removed paths."""
    if not backups_dir.is_dir():
        return []
    limit = max(1, int(keep))
    candidates = sorted(
        (p for p in backups_dir.glob("documents_pre_v*.db") if p.is_file()),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )
    removed: list[Path] = []
    for stale in candidates[limit:]:
        try:
            stale.unlink(missing_ok=True)
            removed.append(stale)
        except OSError as exc:
            logger.warning("Không thể xóa bản sao lưu migration cũ %s: %s", stale, exc)
    return removed


def create_pre_migration_backup(
    conn: sqlite3.Connection,
    backups_dir: Path,
    *,
    version_label: str = APP_VERSION,
    max_backups: int = PRE_MIGRATION_BACKUP_RETENTION,
) -> Path:
    """Create a WAL-consistent SQLite backup `documents_pre_v{version}_{timestamp}.db` and prune old ones."""
    target_dir = backups_dir.expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_ver = (version_label or APP_VERSION).strip().lstrip("vV") or APP_VERSION
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup_path = target_dir / f"documents_pre_v{safe_ver}_{ts}.db"

    try:
        conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
    except sqlite3.Error:
        pass

    dest_conn = sqlite3.connect(str(backup_path), timeout=10.0)
    try:
        conn.backup(dest_conn)
        dest_conn.commit()
    finally:
        dest_conn.close()

    prune_pre_migration_backups(target_dir, keep=max_backups)
    logger.info("Đã tự động sao lưu CSDL trước migration: %s", backup_path)
    return backup_path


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

    def __init__(
        self,
        migrations_dir: Path | None = None,
        *,
        backups_dir: Path | None = None,
        max_pre_migration_backups: int = PRE_MIGRATION_BACKUP_RETENTION,
    ) -> None:
        self.migrations_dir = resolve_migrations_dir(migrations_dir)
        self.backups_dir = backups_dir
        self.max_pre_migration_backups = max(1, int(max_pre_migration_backups))
        self.last_backup_path: Path | None = None

    @staticmethod
    def _infer_main_db_path(conn: sqlite3.Connection) -> Path | None:
        try:
            for row in conn.execute("PRAGMA database_list;").fetchall():
                if str(row[1]) == "main" and row[2]:
                    raw = str(row[2]).strip()
                    if raw and raw != ":memory:":
                        return Path(raw)
        except sqlite3.Error:
            return None
        return None

    @staticmethod
    def _has_existing_schema(conn: sqlite3.Connection, applied: set[str]) -> bool:
        if applied:
            return True
        rows = conn.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type = 'table'
              AND name NOT LIKE 'sqlite_%'
              AND name != 'schema_migrations'
            LIMIT 1
            """
        ).fetchall()
        return bool(rows)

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

    def apply_pending(
        self,
        conn: sqlite3.Connection,
        *,
        db_path: Path | None = None,
        backups_dir: Path | None = None,
        version_label: str = APP_VERSION,
    ) -> list[str]:
        """Auto-backup existing DB if migrations are pending, then apply all pending SQL scripts."""
        self.ensure_migrations_table(conn)
        applied = self.get_applied_versions(conn)
        pending = [
            (version, filename, sql_path)
            for version, filename, sql_path in self.discover_migrations()
            if version not in applied
        ]
        if not pending:
            return []

        if self._has_existing_schema(conn, applied):
            target_backups_dir = backups_dir or self.backups_dir
            if target_backups_dir is None:
                resolved_db = db_path or self._infer_main_db_path(conn)
                if resolved_db is not None:
                    target_backups_dir = resolve_backups_dir_for_db(resolved_db)
            if target_backups_dir is not None:
                self.last_backup_path = create_pre_migration_backup(
                    conn,
                    target_backups_dir,
                    version_label=version_label,
                    max_backups=self.max_pre_migration_backups,
                )

        newly_applied: list[str] = []
        for version, filename, sql_path in pending:
            sql_script = sql_path.read_text(encoding="utf-8")
            with conn:
                conn.executescript(sql_script)
                conn.execute(
                    "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                    (version, filename),
                )
            newly_applied.append(version)

        return newly_applied
