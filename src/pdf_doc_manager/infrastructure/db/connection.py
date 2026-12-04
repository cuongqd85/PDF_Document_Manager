"""SQLite connection manager implementing WAL, Foreign Keys, Integrity checks, and Single-Writer."""

from __future__ import annotations

import os
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from pdf_doc_manager.config import DatabaseConfig
from pdf_doc_manager.infrastructure.db.migrator import MigrationRunner


class DatabaseManager:
    """Thread-safe SQLite manager using a single serialized writer and WAL concurrent readers."""

    def __init__(
        self,
        db_path: Path,
        config: DatabaseConfig | None = None,
        migrations_dir: Path | None = None,
        backups_dir: Path | None = None,
    ) -> None:
        self.db_path = db_path.expanduser().resolve()
        self.config = config or DatabaseConfig()
        self.migrator = MigrationRunner(
            migrations_dir=migrations_dir,
            backups_dir=backups_dir,
        )
        self._write_lock = threading.RLock()
        self._writer_conn: sqlite3.Connection | None = None
        self._read_lock = threading.RLock()
        self._read_conns: dict[int, sqlite3.Connection] = {}
        self._initialized = False

    def _configure_connection(self, conn: sqlite3.Connection) -> None:
        conn.row_factory = sqlite3.Row
        busy_ms = int(self.config.busy_timeout_ms) if self.config.busy_timeout_ms > 0 else 5000
        conn.execute(f"PRAGMA busy_timeout = {busy_ms};")
        fk_value = "ON" if self.config.foreign_keys else "OFF"
        conn.execute(f"PRAGMA foreign_keys = {fk_value};")
        journal_mode = (self.config.journal_mode or "WAL").strip() or "WAL"
        synchronous = (self.config.synchronous or "NORMAL").strip() or "NORMAL"
        conn.execute(f"PRAGMA journal_mode = {journal_mode};")
        conn.execute(f"PRAGMA synchronous = {synchronous};")
        conn.execute("PRAGMA cache_size = -32000;")
        conn.execute("PRAGMA temp_store = MEMORY;")

    def _get_writer_connection(self) -> sqlite3.Connection:
        if self._writer_conn is None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=max(1.0, self.config.busy_timeout_ms / 1000.0),
                check_same_thread=False,
                isolation_level=None,
            )
            self._configure_connection(conn)
            self._writer_conn = conn
        return self._writer_conn

    @staticmethod
    def _ensure_performance_indexes(conn: sqlite3.Connection) -> None:
        """Create non-destructive performance indexes safely without modifying migrations."""
        tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if "documents" in tables:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_file_name ON documents(file_name);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_updated_at ON documents(updated_at DESC, id DESC);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_project_status_date "
                "ON documents(project_id, review_status, issue_date);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_folder_status_date "
                "ON documents(folder_id, review_status, issue_date);"
            )
        if "ocr_cache" in tables:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ocr_cache_lookup "
                "ON ocr_cache(file_sha256, page_number, engine, engine_version, language, dpi);"
            )

    def initialize(self) -> list[str]:
        """Initialize the database file, pragmas, pre-migration backup, migrations, and integrity checks."""
        with self._write_lock:
            conn = self._get_writer_connection()
            applied = self.migrator.apply_pending(conn, db_path=self.db_path)
            self._ensure_performance_indexes(conn)
            if not self.check_fts5_support():
                raise RuntimeError("SQLite FTS5 extension is required but unavailable.")
            ok, messages = self.check_integrity()
            if not ok:
                raise RuntimeError(f"SQLite integrity check failed: {messages}")
            self._initialized = True
            return applied

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Acquire the single-writer lock and execute work inside an atomic transaction."""
        with self._write_lock:
            conn = self._get_writer_connection()
            conn.execute("BEGIN IMMEDIATE;")
            try:
                yield conn
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            else:
                conn.execute("COMMIT;")

    def _open_read_connection(self) -> sqlite3.Connection:
        busy_ms = int(self.config.busy_timeout_ms) if self.config.busy_timeout_ms > 0 else 5000
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=max(5.0, busy_ms / 1000.0),
            check_same_thread=False,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {busy_ms};")
        fk_value = "ON" if self.config.foreign_keys else "OFF"
        conn.execute(f"PRAGMA foreign_keys = {fk_value};")
        journal_mode = (self.config.journal_mode or "WAL").strip() or "WAL"
        synchronous = (self.config.synchronous or "NORMAL").strip() or "NORMAL"
        conn.execute(f"PRAGMA journal_mode = {journal_mode};")
        conn.execute(f"PRAGMA synchronous = {synchronous};")
        conn.execute("PRAGMA cache_size = -32000;")
        conn.execute("PRAGMA temp_store = MEMORY;")
        return conn

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        """Reuse a per-thread WAL autocommit read connection (closed on manager.close())."""
        tid = threading.get_ident()
        with self._read_lock:
            conn = self._read_conns.get(tid)
            if conn is not None:
                try:
                    # Lightweight check that cached connection was not closed externally
                    conn.in_transaction
                except sqlite3.Error:
                    conn = None
            if conn is None:
                conn = self._open_read_connection()
                self._read_conns[tid] = conn
        yield conn

    def check_integrity(self) -> tuple[bool, list[str]]:
        """Run SQLite PRAGMA integrity_check and return (is_ok, messages)."""
        with self._write_lock:
            conn = self._get_writer_connection()
            rows = conn.execute("PRAGMA integrity_check;").fetchall()
            messages = [str(row[0]) for row in rows]
            return (messages == ["ok"], messages)

    def check_fts5_support(self) -> bool:
        """Verify that SQLite has FTS5 enabled and documents_fts is queryable."""
        with self._write_lock:
            conn = self._get_writer_connection()
            try:
                conn.execute("SELECT count(*) FROM documents_fts;").fetchone()
                return True
            except sqlite3.OperationalError:
                return False

    def get_pragma_status(self) -> dict[str, object]:
        """Inspect active SQLite PRAGMA values for diagnostics."""
        with self._write_lock:
            conn = self._get_writer_connection()
            journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            synchronous = conn.execute("PRAGMA synchronous;").fetchone()[0]
            foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
            busy_timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
            cache_size = conn.execute("PRAGMA cache_size;").fetchone()[0]
            temp_store = conn.execute("PRAGMA temp_store;").fetchone()[0]
            return {
                "journal_mode": str(journal_mode).lower(),
                "synchronous": int(synchronous),
                "foreign_keys": int(foreign_keys),
                "busy_timeout": int(busy_timeout),
                "cache_size": int(cache_size),
                "temp_store": int(temp_store),
            }

    def list_tables(self) -> list[str]:
        """Return all user tables and virtual tables present in the database."""
        with self.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type IN ('table', 'view')
                  AND name NOT LIKE 'sqlite_%'
                ORDER BY name
                """
            ).fetchall()
            return [str(row[0]) for row in rows]

    def get_applied_schema_versions(self) -> list[str]:
        """Return sorted applied migration versions from schema_migrations."""
        with self.read_connection() as conn:
            rows = conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
            return [str(row[0]) for row in rows]

    def backup_to(self, dest_db_path: Path) -> Path:
        """Create a WAL-consistent SQLite snapshot via the Online Backup API."""
        target = dest_db_path.expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._write_lock:
            src_conn = self._get_writer_connection()
            try:
                src_conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            except sqlite3.Error:
                pass
            if target.exists():
                target.unlink()
            dest_conn = sqlite3.connect(str(target), timeout=10.0)
            try:
                src_conn.backup(dest_conn)
                dest_conn.commit()
            finally:
                dest_conn.close()

        check_conn = sqlite3.connect(str(target), timeout=10.0)
        try:
            rows = check_conn.execute("PRAGMA integrity_check;").fetchall()
            messages = [str(row[0]) for row in rows]
            if messages != ["ok"]:
                raise RuntimeError(f"Snapshot backup integrity check failed: {messages}")
        finally:
            check_conn.close()
        return target

    def replace_database_from(self, source_db_path: Path) -> None:
        """Atomically replace the live SQLite database with automatic rollback on error."""
        src = source_db_path.expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Không tìm thấy tệp CSDL nguồn: {src}")

        check_conn = sqlite3.connect(str(src), timeout=10.0)
        try:
            rows = check_conn.execute("PRAGMA integrity_check;").fetchall()
            if [str(row[0]) for row in rows] != ["ok"]:
                raise RuntimeError(f"Tệp CSDL khôi phục không toàn vẹn: {rows}")
        finally:
            check_conn.close()

        with self._write_lock:
            rollback_path = self.db_path.with_suffix(".db.rollback")
            had_existing = self.db_path.exists()
            if had_existing:
                self.backup_to(rollback_path)

            self.close()
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{self.db_path}{suffix}")
                if sidecar.exists():
                    sidecar.unlink()

            staged_path = self.db_path.with_suffix(".db.restoring")
            try:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, staged_path)
                os.replace(staged_path, self.db_path)
                self.initialize()
            except Exception as exc:
                if staged_path.exists():
                    staged_path.unlink(missing_ok=True)
                self.close()
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(f"{self.db_path}{suffix}")
                    if sidecar.exists():
                        sidecar.unlink()
                if had_existing and rollback_path.exists():
                    os.replace(rollback_path, self.db_path)
                    self.initialize()
                raise RuntimeError(f"Khôi phục CSDL thất bại (đã rollback): {exc}") from exc
            else:
                if rollback_path.exists():
                    rollback_path.unlink(missing_ok=True)

    def close(self) -> None:
        """Close the single-writer connection and all cached read connections cleanly."""
        with self._read_lock:
            for r_conn in self._read_conns.values():
                try:
                    r_conn.close()
                except sqlite3.Error:
                    pass
            self._read_conns.clear()
        with self._write_lock:
            if self._writer_conn is not None:
                try:
                    self._writer_conn.close()
                finally:
                    self._writer_conn = None
                    self._initialized = False

    def __enter__(self) -> DatabaseManager:
        self.initialize()
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()
