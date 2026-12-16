"""WAL-safe SQLite & configuration Backup / Restore application service (offline, pure Python)."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.constants import APP_NAME, APP_VERSION
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("application.backup")

BACKUP_FORMAT_VERSION = 1
DB_ARCHIVE_NAME = "pdf_doc_manager.db"
CONFIG_ARCHIVE_NAME = "config.json"
MANIFEST_ARCHIVE_NAME = "manifest.json"
REQUIRED_TABLES = ("documents", "watched_folders", "schema_migrations")


class BackupError(RuntimeError):
    """Raised when backup creation, verification, or restoration fails safely."""


@dataclass(slots=True)
class BackupManifest:
    """Metadata stored in manifest.json inside every backup ZIP archive."""

    format_version: int
    app_name: str
    app_version: str
    created_at: str
    schema_versions: list[str]
    highest_schema_version: str
    db_integrity: list[str]
    db_sha256: str
    db_size_bytes: int
    config_included: bool
    config_sha256: str | None
    counts: dict[str, int] = field(default_factory=dict)
    included_items: list[str] = field(default_factory=list)
    excluded_items: list[str] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BackupManifest:
        try:
            return cls(
                format_version=int(raw["format_version"]),
                app_name=str(raw.get("app_name", APP_NAME)),
                app_version=str(raw.get("app_version", "unknown")),
                created_at=str(raw.get("created_at", "")),
                schema_versions=[str(v) for v in raw.get("schema_versions", [])],
                highest_schema_version=str(raw.get("highest_schema_version", "")),
                db_integrity=[str(x) for x in raw.get("db_integrity", [])],
                db_sha256=str(raw["db_sha256"]),
                db_size_bytes=int(raw.get("db_size_bytes", 0)),
                config_included=bool(raw.get("config_included", False)),
                config_sha256=(
                    str(raw["config_sha256"]) if raw.get("config_sha256") else None
                ),
                counts={str(k): int(v) for k, v in dict(raw.get("counts", {})).items()},
                included_items=[str(x) for x in raw.get("included_items", [])],
                excluded_items=[str(x) for x in raw.get("excluded_items", [])],
                note=str(raw.get("note", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise BackupError(f"Tệp manifest.json không hợp lệ: {exc}") from exc


@dataclass(slots=True)
class BackupResult:
    """Result returned after successfully writing a backup archive."""

    zip_path: Path
    size_bytes: int
    manifest: BackupManifest


@dataclass(slots=True)
class BackupVerification:
    """Validation report for a backup ZIP archive prior to restore."""

    zip_path: Path
    is_valid: bool
    manifest: BackupManifest | None = None
    integrity_messages: list[str] = field(default_factory=list)
    schema_compatible: bool = False
    error_message: str = ""


@dataclass(slots=True)
class RestoreResult:
    """Result returned after restoring a backup into the live database."""

    source_zip_path: Path
    pre_restore_backup_path: Path
    restored_config: bool
    integrity_ok: bool
    fts5_ok: bool
    manifest: BackupManifest


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _schema_sort_key(version: str) -> tuple[int, str]:
    digits = "".join(ch for ch in version if ch.isdigit())
    return (int(digits) if digits else -1, version)


class BackupService:
    """Creates, validates, and atomically restores WAL-safe database + config backups."""

    def __init__(self, db: DatabaseManager, config: AppConfig) -> None:
        self.db = db
        self.config = config

    def default_backup_dir(self) -> Path:
        return self.config.paths.base_dir / "backups"

    @staticmethod
    def suggest_backup_filename(prefix: str = "PDFDocManager_Backup") -> str:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return f"{prefix}_{stamp}.zip"

    def get_last_backup_info(self) -> dict[str, Any] | None:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?",
                ("last_backup_info",),
            ).fetchone()
            if not row:
                return None
            try:
                parsed = json.loads(row["value_json"])
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None

    def _record_last_backup_info(self, result: BackupResult) -> None:
        payload = json.dumps(
            {
                "zip_path": str(result.zip_path),
                "created_at": result.manifest.created_at,
                "size_bytes": result.size_bytes,
                "documents_count": result.manifest.counts.get("documents", 0),
                "schema_version": result.manifest.highest_schema_version,
            },
            ensure_ascii=False,
        )
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value_json)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                ("last_backup_info", payload),
            )

    def _collect_counts(self) -> dict[str, int]:
        tables = (
            "documents",
            "ocr_cache",
            "ocr_page_results",
            "document_audit_logs",
            "watched_folders",
            "projects",
        )
        counts: dict[str, int] = {}
        with self.db.read_connection() as conn:
            for tbl in tables:
                try:
                    row = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
                    counts[tbl] = int(row[0]) if row else 0
                except sqlite3.Error:
                    counts[tbl] = 0
        return counts

    def _create_backup_internal(
        self,
        dest_zip_path: Path,
        *,
        note: str = "",
        record_last: bool = True,
    ) -> BackupResult:
        target = dest_zip_path.expanduser().resolve()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BackupError(
                f"Không thể tạo thư mục lưu sao lưu '{target.parent}': {exc}"
            ) from exc

        ok_live, live_msgs = self.db.check_integrity()
        if not ok_live:
            raise BackupError(
                f"Cơ sở dữ liệu hiện tại không vượt qua integrity_check: {live_msgs}"
            )

        schema_versions = self.db.get_applied_schema_versions()
        highest_schema = (
            max(schema_versions, key=_schema_sort_key) if schema_versions else ""
        )
        counts = self._collect_counts()

        with tempfile.TemporaryDirectory(prefix="pdm_backup_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            snapshot_db = tmp_dir / DB_ARCHIVE_NAME
            try:
                self.db.backup_to(snapshot_db)
            except Exception as exc:
                raise BackupError(f"Không thể trích xuất snapshot SQLite: {exc}") from exc

            db_sha256 = _sha256_file(snapshot_db)
            db_size = snapshot_db.stat().st_size

            config_file = self.config.paths.config_path
            config_included = config_file.is_file()
            config_sha256 = _sha256_file(config_file) if config_included else None

            included = [
                "Cơ sở dữ liệu SQLite (metadata văn bản, OCR cache, khóa trường, chỉnh sửa, AuditLog, dự án, thư mục quét)"
            ]
            if config_included:
                included.append("Tệp cấu hình config.json")
            excluded = [
                "Các file PDF gốc trên ổ đĩa (chương trình không sao lưu file PDF gốc mặc định)",
                "Nhật ký log và ảnh render tạm thời",
            ]

            manifest = BackupManifest(
                format_version=BACKUP_FORMAT_VERSION,
                app_name=APP_NAME,
                app_version=APP_VERSION,
                created_at=datetime.now(timezone.utc).isoformat(),
                schema_versions=schema_versions,
                highest_schema_version=highest_schema,
                db_integrity=live_msgs,
                db_sha256=db_sha256,
                db_size_bytes=db_size,
                config_included=config_included,
                config_sha256=config_sha256,
                counts=counts,
                included_items=included,
                excluded_items=excluded,
                note=note.strip(),
            )
            manifest_path = tmp_dir / MANIFEST_ARCHIVE_NAME
            manifest_path.write_text(
                json.dumps(manifest.to_dict(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

            staged_zip = target.with_name(f".{target.name}.tmp")
            try:
                with zipfile.ZipFile(
                    staged_zip, mode="w", compression=zipfile.ZIP_DEFLATED
                ) as zf:
                    zf.write(snapshot_db, arcname=DB_ARCHIVE_NAME)
                    zf.write(manifest_path, arcname=MANIFEST_ARCHIVE_NAME)
                    if config_included:
                        zf.write(config_file, arcname=CONFIG_ARCHIVE_NAME)
                os.replace(staged_zip, target)
            except OSError as exc:
                if staged_zip.exists():
                    staged_zip.unlink(missing_ok=True)
                raise BackupError(
                    f"Không thể ghi file sao lưu '{target}' (file có thể đang bị khóa hoặc chỉ đọc): {exc}"
                ) from exc

        result = BackupResult(
            zip_path=target,
            size_bytes=target.stat().st_size,
            manifest=manifest,
        )
        if record_last:
            self._record_last_backup_info(result)
        logger.info(
            "Đã tạo bản sao lưu thành công: %s (%d bytes, docs=%d)",
            target,
            result.size_bytes,
            manifest.counts.get("documents", 0),
        )
        return result

    def create_backup(
        self,
        dest_zip_path: Path | None = None,
        *,
        note: str = "",
    ) -> BackupResult:
        """Create a WAL-safe ZIP backup containing the SQLite DB, manifest.json, and config.json."""
        target = (
            dest_zip_path
            if dest_zip_path is not None
            else self.default_backup_dir() / self.suggest_backup_filename()
        )
        return self._create_backup_internal(target, note=note, record_last=True)

    def create_auto_safety_checkpoint(
        self,
        reason: str = "auto",
        *,
        max_keep: int = 5,
    ) -> BackupResult | None:
        """Create a lightweight WAL-safe auto-checkpoint and rotate older checkpoints (best-effort)."""
        try:
            ckpt_dir = self.default_backup_dir() / "auto_checkpoints"
            ckpt_dir.mkdir(parents=True, exist_ok=True)
            safe_reason = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in (reason or "auto"))[:40]
            target = ckpt_dir / self.suggest_backup_filename(prefix=f"AutoCheckpoint_{safe_reason}")
            res = self._create_backup_internal(target, note=f"Auto safety checkpoint: {reason}", record_last=False)
            # Rotate older auto-checkpoints keeping newest `max_keep`
            existing = sorted(
                ckpt_dir.glob("AutoCheckpoint_*.zip"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in existing[max(1, int(max_keep)) :]:
                try:
                    old.unlink()
                except OSError:
                    pass
            return res
        except Exception as exc:
            logger.debug("Bỏ qua lỗi tạo auto-checkpoint (%s): %s", reason, exc)
            return None

    def ensure_periodic_backup(
        self,
        interval_days: int = 7,
        *,
        max_keep: int = 5,
    ) -> BackupResult | None:
        """Create an automatic periodic backup if the last backup is older than `interval_days`."""
        try:
            counts = self._collect_counts()
            if counts.get("documents", 0) <= 0:
                return None
            last = self.get_last_backup_info()
            if last and last.get("created_at"):
                try:
                    last_dt = datetime.fromisoformat(str(last["created_at"]).replace("Z", "+00:00"))
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=timezone.utc)
                    age_days = (datetime.now(timezone.utc) - last_dt).total_seconds() / 86400.0
                    if age_days < float(max(1, interval_days)):
                        return None
                except Exception:
                    pass
            res = self.create_auto_safety_checkpoint("periodic_7d", max_keep=max_keep)
            if res is not None:
                self._record_last_backup_info(res)
            return res
        except Exception as exc:
            logger.debug("Bỏ qua lỗi kiểm tra sao lưu định kỳ: %s", exc)
            return None

    def _max_supported_schema_version(self) -> str:
        discovered = self.db.migrator.discover_migrations()
        if not discovered:
            return ""
        return max((v for v, _, _ in discovered), key=_schema_sort_key)

    @staticmethod
    def _validate_zip_members(zf: zipfile.ZipFile) -> set[str]:
        names: set[str] = set()
        for info in zf.infolist():
            norm = info.filename.replace("\\", "/")
            if (
                norm.startswith("/")
                or ".." in norm.split("/")
                or (len(norm) >= 2 and norm[1] == ":")
            ):
                raise BackupError(f"Đường dẫn bên trong ZIP không an toàn: {info.filename}")
            names.add(info.filename)
        return names

    def verify_backup(self, zip_path: Path) -> BackupVerification:
        """Validate ZIP integrity, manifest, SHA-256 hashes, schema compatibility, and SQLite health."""
        src = zip_path.expanduser().resolve()
        if not src.is_file():
            return BackupVerification(
                zip_path=src,
                is_valid=False,
                error_message=f"Không tìm thấy tệp sao lưu: {src}",
            )

        try:
            with zipfile.ZipFile(src, mode="r") as zf:
                names = self._validate_zip_members(zf)
                if MANIFEST_ARCHIVE_NAME not in names or DB_ARCHIVE_NAME not in names:
                    return BackupVerification(
                        zip_path=src,
                        is_valid=False,
                        error_message="File ZIP thiếu manifest.json hoặc pdf_doc_manager.db.",
                    )

                try:
                    manifest_raw = json.loads(
                        zf.read(MANIFEST_ARCHIVE_NAME).decode("utf-8")
                    )
                    manifest = BackupManifest.from_dict(manifest_raw)
                except (UnicodeDecodeError, json.JSONDecodeError, BackupError) as exc:
                    return BackupVerification(
                        zip_path=src,
                        is_valid=False,
                        error_message=f"Không đọc được manifest.json: {exc}",
                    )

                if manifest.format_version > BACKUP_FORMAT_VERSION:
                    return BackupVerification(
                        zip_path=src,
                        is_valid=False,
                        manifest=manifest,
                        error_message=(
                            f"Phiên bản gói sao lưu ({manifest.format_version}) mới hơn "
                            f"phiên bản phần mềm hỗ trợ ({BACKUP_FORMAT_VERSION})."
                        ),
                    )

                max_supported = self._max_supported_schema_version()
                schema_ok = True
                if max_supported and manifest.highest_schema_version:
                    schema_ok = _schema_sort_key(
                        manifest.highest_schema_version
                    ) <= _schema_sort_key(max_supported)
                if not schema_ok:
                    return BackupVerification(
                        zip_path=src,
                        is_valid=False,
                        manifest=manifest,
                        schema_compatible=False,
                        error_message=(
                            f"Phiên bản schema trong sao lưu ({manifest.highest_schema_version}) "
                            f"cao hơn phiên bản ứng dụng hiện tại ({max_supported})."
                        ),
                    )

                with tempfile.TemporaryDirectory(prefix="pdm_verify_") as tmp_dir_str:
                    tmp_dir = Path(tmp_dir_str)
                    extracted_db = tmp_dir / DB_ARCHIVE_NAME
                    extracted_db.write_bytes(zf.read(DB_ARCHIVE_NAME))

                    actual_sha = _sha256_file(extracted_db)
                    if actual_sha.lower() != manifest.db_sha256.lower():
                        return BackupVerification(
                            zip_path=src,
                            is_valid=False,
                            manifest=manifest,
                            schema_compatible=schema_ok,
                            error_message="Checksum SHA-256 của CSDL trong bản sao lưu không khớp (tệp có thể đã bị hỏng).",
                        )

                    if CONFIG_ARCHIVE_NAME in names:
                        cfg_bytes = zf.read(CONFIG_ARCHIVE_NAME)
                        cfg_sha = hashlib.sha256(cfg_bytes).hexdigest()
                        if (
                            manifest.config_sha256
                            and cfg_sha.lower() != manifest.config_sha256.lower()
                        ):
                            return BackupVerification(
                                zip_path=src,
                                is_valid=False,
                                manifest=manifest,
                                schema_compatible=schema_ok,
                                error_message="Checksum SHA-256 của config.json không khớp.",
                            )
                        try:
                            json.loads(cfg_bytes.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                            return BackupVerification(
                                zip_path=src,
                                is_valid=False,
                                manifest=manifest,
                                schema_compatible=schema_ok,
                                error_message=f"Tệp config.json trong bản sao lưu bị lỗi: {exc}",
                            )

                    conn = sqlite3.connect(str(extracted_db), timeout=10.0)
                    try:
                        rows = conn.execute("PRAGMA integrity_check;").fetchall()
                        integrity_msgs = [str(r[0]) for r in rows]
                        if integrity_msgs != ["ok"]:
                            return BackupVerification(
                                zip_path=src,
                                is_valid=False,
                                manifest=manifest,
                                integrity_messages=integrity_msgs,
                                schema_compatible=schema_ok,
                                error_message=f"SQLite integrity_check thất bại: {integrity_msgs}",
                            )
                        existing_tables = {
                            str(r[0])
                            for r in conn.execute(
                                "SELECT name FROM sqlite_master WHERE type='table'"
                            ).fetchall()
                        }
                        missing_tables = [
                            t for t in REQUIRED_TABLES if t not in existing_tables
                        ]
                        if missing_tables:
                            return BackupVerification(
                                zip_path=src,
                                is_valid=False,
                                manifest=manifest,
                                integrity_messages=integrity_msgs,
                                schema_compatible=schema_ok,
                                error_message=f"CSDL sao lưu thiếu bảng bắt buộc: {', '.join(missing_tables)}",
                            )
                    except sqlite3.Error as exc:
                        return BackupVerification(
                            zip_path=src,
                            is_valid=False,
                            manifest=manifest,
                            schema_compatible=schema_ok,
                            error_message=f"Tệp DB trong bản sao lưu không đọc được: {exc}",
                        )
                    finally:
                        conn.close()

                return BackupVerification(
                    zip_path=src,
                    is_valid=True,
                    manifest=manifest,
                    integrity_messages=integrity_msgs,
                    schema_compatible=True,
                )
        except (zipfile.BadZipFile, OSError, BackupError) as exc:
            return BackupVerification(
                zip_path=src,
                is_valid=False,
                error_message=f"Tệp sao lưu không hợp lệ hoặc bị hỏng: {exc}",
            )

    def restore_backup(
        self,
        zip_path: Path,
        *,
        restore_config: bool = True,
        pre_restore_backup_dir: Path | None = None,
    ) -> RestoreResult:
        """Verify backup, create automatic safety backup of live DB, and restore atomically."""
        verification = self.verify_backup(zip_path)
        if not verification.is_valid or verification.manifest is None:
            raise BackupError(
                verification.error_message or "Tệp sao lưu không hợp lệ."
            )

        safety_dir = (
            pre_restore_backup_dir.expanduser().resolve()
            if pre_restore_backup_dir is not None
            else self.default_backup_dir()
        )
        safety_zip = safety_dir / self.suggest_backup_filename(prefix="pre_restore")
        safety_res = self._create_backup_internal(
            safety_zip,
            note="Sao lưu an toàn tự động trước khi khôi phục",
            record_last=False,
        )

        restored_cfg = False
        with tempfile.TemporaryDirectory(prefix="pdm_restore_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            with zipfile.ZipFile(verification.zip_path, mode="r") as zf:
                extracted_db = tmp_dir / DB_ARCHIVE_NAME
                extracted_db.write_bytes(zf.read(DB_ARCHIVE_NAME))

                cfg_raw: dict[str, Any] | None = None
                if restore_config and CONFIG_ARCHIVE_NAME in zf.namelist():
                    cfg_raw = json.loads(
                        zf.read(CONFIG_ARCHIVE_NAME).decode("utf-8")
                    )

            try:
                self.db.replace_database_from(extracted_db)
            except Exception as exc:
                raise BackupError(f"Không thể khôi phục cơ sở dữ liệu: {exc}") from exc

            if cfg_raw is not None:
                try:
                    self.config.apply_persisted_dict(cfg_raw)
                    self.config.save()
                    restored_cfg = True
                except Exception as exc:
                    logger.warning(
                        "Đã khôi phục CSDL nhưng không áp dụng được config.json: %s", exc
                    )

        integrity_ok, _ = self.db.check_integrity()
        fts5_ok = self.db.check_fts5_support()
        if not integrity_ok or not fts5_ok:
            raise BackupError(
                "Sau khi khôi phục, kiểm tra toàn vẹn CSDL hoặc FTS5 không đạt."
            )

        logger.info(
            "Đã khôi phục dữ liệu thành công từ '%s' (bản an toàn trước khi khôi phục: '%s')",
            verification.zip_path,
            safety_res.zip_path,
        )
        return RestoreResult(
            source_zip_path=verification.zip_path,
            pre_restore_backup_path=safety_res.zip_path,
            restored_config=restored_cfg,
            integrity_ok=integrity_ok,
            fts5_ok=fts5_ok,
            manifest=verification.manifest,
        )
