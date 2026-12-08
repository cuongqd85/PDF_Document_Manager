"""SQLite connection manager implementing WAL, TLS read connections, Reader Barrier, and Single-Writer."""

from __future__ import annotations

import contextlib
import itertools
import os
import shutil
import sqlite3
import threading
import time
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from pdf_doc_manager.config import DatabaseConfig
from pdf_doc_manager.infrastructure.db.migrator import MigrationRunner

_SQLITE_MAGIC_HEADER = b"SQLite format 3\x00"


class DatabaseBusyError(RuntimeError):
    """Raised when SQLite cannot be quiesced or file handles remain locked during Restore."""


class DatabaseClosedError(RuntimeError):
    """Raised when attempting to read/write after terminal ``DatabaseManager.close(final=True)``."""


class _ReadSlot:
    """Lightweight TLS wrapper destroyed immediately by PyThreadState_Clear() on thread exit."""

    __slots__ = ("conn", "generation", "finalizer", "__weakref__")

    def __init__(
        self,
        conn: sqlite3.Connection,
        generation: int,
    ) -> None:
        self.conn = conn
        self.generation = generation
        self.finalizer: weakref.finalize | None = None


def _finalize_read_conn(
    live_lock: threading.Lock,
    live: dict[int, tuple[sqlite3.Connection, weakref.finalize]],
    token: int,
    conn: sqlite3.Connection,
) -> None:
    """Minimalist finalizer safe during PyThreadState_Clear (no logging, no gate lock)."""
    with live_lock:
        entry = live.get(token)
        if entry is not None and entry[0] is conn:
            del live[token]
    try:
        conn.close()
    except Exception:
        pass


def _replace_with_retry(
    src: Path,
    dst: Path,
    *,
    attempts: int = 10,
    delay_s: float = 0.2,
) -> None:
    """Atomically replace ``dst`` with ``src``, retrying briefly for transient Defender/Indexer locks."""
    for idx in range(max(1, attempts)):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if idx == attempts - 1:
                raise
            time.sleep(delay_s)


def _assert_db_released(db_path: Path) -> None:
    """Verify no zombie or external handles still hold the WAL/SHM sidecar files."""
    for suffix in ("-wal", "-shm"):
        side = Path(f"{db_path}{suffix}")
        if side.exists():
            try:
                side.unlink()
            except PermissionError as exc:
                raise DatabaseBusyError(
                    f"Tệp {side.name} vẫn đang được giữ bởi tiến trình/kết nối khác – hủy khôi phục."
                ) from exc


class DatabaseManager:
    """Thread-safe SQLite manager using a single serialized writer and TLS WAL concurrent readers."""

    def __init__(
        self,
        db_path: Path,
        config: DatabaseConfig | None = None,
        migrations_dir: Path | None = None,
        backups_dir: Path | None = None,
        gate_timeout_s: float = 15.0,
    ) -> None:
        self.db_path = db_path.expanduser().resolve()
        self.config = config or DatabaseConfig()
        self.migrator = MigrationRunner(
            migrations_dir=migrations_dir,
            backups_dir=backups_dir,
        )
        self._write_lock = threading.RLock()
        self._writer_conn: sqlite3.Connection | None = None
        self._initialized = False

        # TLS read connection pool + atomic Condition reader barrier (P1.2-A..G)
        self._tls = threading.local()
        self._gate = threading.Condition(threading.Lock())
        self._active_readers = 0
        self._closing = False
        self._closed_final = False
        self._generation = 0
        self._gate_timeout_s = max(1.0, float(gate_timeout_s))

        self._live_lock = threading.Lock()
        self._live: dict[int, tuple[sqlite3.Connection, weakref.finalize]] = {}
        self._token_seq = itertools.count(1)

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
        with self._gate:
            if self._closed_final:
                raise DatabaseClosedError("Cơ sở dữ liệu đã đóng (terminal close).")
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

    def _close_writer(self) -> None:
        if self._writer_conn is not None:
            try:
                self._writer_conn.close()
            finally:
                self._writer_conn = None
                self._initialized = False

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
            tls = self._tls
            prev_wd = int(getattr(tls, "write_depth", 0) or 0)
            tls.write_depth = prev_wd + 1
            try:
                conn = self._get_writer_connection()
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    yield conn
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
                else:
                    conn.execute("COMMIT;")
            finally:
                tls.write_depth = prev_wd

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
        synchronous = (self.config.synchronous or "NORMAL").strip() or "NORMAL"
        conn.execute(f"PRAGMA synchronous = {synchronous};")
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA cache_size = -32000;")
        conn.execute("PRAGMA temp_store = MEMORY;")
        return conn

    def _new_read_slot(self, generation: int) -> _ReadSlot:
        conn = self._open_read_connection()
        token = next(self._token_seq)
        slot = _ReadSlot(conn=conn, generation=generation)
        fin = weakref.finalize(
            slot,
            _finalize_read_conn,
            self._live_lock,
            self._live,
            token,
            conn,
        )
        slot.finalizer = fin
        with self._live_lock:
            self._live[token] = (conn, fin)
        return slot

    def _close_all_readers(self) -> None:
        with self._live_lock:
            entries = list(self._live.values())
        for _conn, fin in entries:
            fin()

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        """Reuse a per-thread TLS WAL read-only connection with atomic gate and clean teardown."""
        tls = self._tls
        depth = int(getattr(tls, "depth", 0) or 0)
        gen = self._generation
        if depth == 0:
            with self._gate:
                if self._closed_final:
                    raise DatabaseClosedError("Cơ sở dữ liệu đã đóng.")
                # Threads holding _write_lock bypass gate to avoid write_lock <-> reader barrier deadlock
                if int(getattr(tls, "write_depth", 0) or 0) == 0:
                    if not self._gate.wait_for(
                        lambda: (not self._closing) or self._closed_final,
                        timeout=self._gate_timeout_s,
                    ):
                        raise DatabaseBusyError(
                            "Cơ sở dữ liệu đang được khôi phục, vui lòng thử lại."
                        )
                    if self._closed_final:
                        raise DatabaseClosedError("Cơ sở dữ liệu đã đóng.")
                self._active_readers += 1
                gen = self._generation
        tls.depth = depth + 1
        try:
            slot: _ReadSlot | None = getattr(tls, "slot", None)
            if depth == 0:
                needs_new = (
                    slot is None
                    or slot.generation != gen
                    or slot.finalizer is None
                    or not slot.finalizer.alive
                )
                if not needs_new and slot is not None:
                    try:
                        _ = slot.conn.in_transaction
                    except sqlite3.Error:
                        needs_new = True
                if needs_new:
                    if slot is not None and slot.finalizer is not None:
                        slot.finalizer()
                    slot = self._new_read_slot(gen)
                    tls.slot = slot
            assert slot is not None
            yield slot.conn
        finally:
            tls.depth = depth
            if depth == 0:
                with self._gate:
                    self._active_readers -= 1
                    if self._active_readers == 0:
                        self._gate.notify_all()

    def _quiesce_readers(self, timeout_s: float) -> None:
        """Pause new readers and wait for all active readers to exit BEFORE acquiring `_write_lock`."""
        if int(getattr(self._tls, "depth", 0) or 0) > 0:
            raise RuntimeError(
                "Không được gọi replace_database_from() từ bên trong read_connection()."
            )
        with self._gate:
            if self._closed_final:
                raise DatabaseClosedError("Cơ sở dữ liệu đã đóng.")
            if self._closing:
                raise DatabaseBusyError("Đang có thao tác đóng/khôi phục CSDL khác.")
            self._closing = True
            if not self._gate.wait_for(
                lambda: self._active_readers == 0,
                timeout=max(0.1, float(timeout_s)),
            ):
                active = self._active_readers
                self._closing = False
                self._gate.notify_all()
                raise DatabaseBusyError(
                    f"Còn {active} luồng đang đọc CSDL – hủy khôi phục để bảo toàn dữ liệu."
                )
            self._generation += 1
        self._close_all_readers()

    def _release_gate(self) -> None:
        with self._gate:
            self._closing = False
            self._gate.notify_all()

    def _validate_restore_source(self, src: Path) -> None:
        if not src.is_file():
            raise FileNotFoundError(f"Không tìm thấy tệp CSDL nguồn: {src}")
        with open(src, "rb") as fh:
            header = fh.read(len(_SQLITE_MAGIC_HEADER))
        if header != _SQLITE_MAGIC_HEADER:
            raise RuntimeError("Tệp CSDL khôi phục không đúng định dạng SQLite 3.")
        check_conn = sqlite3.connect(str(src), timeout=10.0)
        try:
            rows = check_conn.execute("PRAGMA integrity_check;").fetchall()
            if [str(row[0]) for row in rows] != ["ok"]:
                raise RuntimeError(f"Tệp CSDL khôi phục không toàn vẹn: {rows}")
        finally:
            check_conn.close()

    def shrink_memory(self) -> None:
        """Release idle SQLite page-cache memory and passively checkpoint WAL (safe when hiding to tray)."""
        with self._write_lock:
            if self._writer_conn is not None and not self._closed_final:
                try:
                    self._writer_conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
                except sqlite3.Error:
                    pass
                try:
                    self._writer_conn.execute("PRAGMA shrink_memory;")
                except sqlite3.Error:
                    pass
        slot: _ReadSlot | None = getattr(self._tls, "slot", None)
        if slot is not None:
            try:
                slot.conn.execute("PRAGMA shrink_memory;")
            except sqlite3.Error:
                pass

    def _total_db_files_bytes(self) -> int:
        total = 0
        for p in (
            self.db_path,
            Path(f"{self.db_path}-wal"),
            Path(f"{self.db_path}-shm"),
        ):
            try:
                if p.is_file():
                    total += int(p.stat().st_size)
            except OSError:
                pass
        return total

    def compact_database(self, *, timeout_s: float = 15.0) -> tuple[int, int]:
        """Quiesce readers, truncate WAL, and run SQLite VACUUM + optimize.

        Returns `(before_bytes, after_bytes)` across `.db`, `-wal`, and `-shm`.
        """
        before_bytes = self._total_db_files_bytes()
        self._quiesce_readers(timeout_s)
        try:
            with self._write_lock:
                conn = self._get_writer_connection()
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                conn.execute("VACUUM;")
                conn.execute("PRAGMA optimize;")
                conn.execute("PRAGMA shrink_memory;")
        finally:
            self._release_gate()
        after_bytes = self._total_db_files_bytes()
        return before_bytes, after_bytes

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
        """Inspect active SQLite PRAGMA values on the primary writer connection for diagnostics."""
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

    def replace_database_from(
        self,
        source_db_path: Path,
        *,
        quiesce_timeout_s: float = 10.0,
    ) -> None:
        """Atomically replace the live SQLite database with reader quiesce & guaranteed rollback."""
        src = source_db_path.expanduser().resolve()
        self._validate_restore_source(src)

        # (1) Quiesce readers BEFORE acquiring _write_lock to prevent write_lock <-> reader deadlock
        self._quiesce_readers(quiesce_timeout_s)
        try:
            with self._write_lock:
                # (2) Second sweep closes any read connections opened by a writer thread bypassing gate
                self._close_all_readers()
                rollback_path = self.db_path.with_suffix(".db.rollback")
                had_existing = self.db_path.exists()
                if had_existing:
                    self.backup_to(rollback_path)

                staged_path = self.db_path.with_suffix(".db.restoring")
                try:
                    self._close_writer()
                    _assert_db_released(self.db_path)
                    self.db_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, staged_path)
                    try:
                        _replace_with_retry(staged_path, self.db_path, attempts=5, delay_s=0.15)
                    except PermissionError as perm_exc:
                        raise DatabaseBusyError(
                            f"Tệp CSDL {self.db_path.name} vẫn đang bị giữ handle – hủy khôi phục."
                        ) from perm_exc
                    self.initialize()
                except Exception as exc:
                    staged_path.unlink(missing_ok=True)
                    self._close_writer()
                    with contextlib.suppress(DatabaseBusyError):
                        _assert_db_released(self.db_path)
                    if had_existing and rollback_path.exists():
                        with contextlib.suppress(PermissionError):
                            _replace_with_retry(rollback_path, self.db_path, attempts=5, delay_s=0.15)
                    self.initialize()
                    if isinstance(exc, DatabaseBusyError):
                        raise
                    raise RuntimeError(f"Khôi phục CSDL thất bại (đã rollback): {exc}") from exc
                else:
                    rollback_path.unlink(missing_ok=True)
        finally:
            self._release_gate()

    def close(self, *, final: bool = False) -> None:
        """Close the single-writer connection and all live TLS read connections cleanly."""
        with self._gate:
            self._closing = True
            self._gate.wait_for(lambda: self._active_readers == 0, timeout=5.0)
            self._generation += 1
            if final:
                self._closed_final = True
        try:
            self._close_all_readers()
            with self._write_lock:
                self._close_writer()
        finally:
            self._release_gate()

    def __enter__(self) -> DatabaseManager:
        self.initialize()
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close(final=True)
