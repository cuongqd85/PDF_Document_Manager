"""Phase 6 tests for WAL-safe Backup & Restore service and Settings UI controls."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from PySide6.QtWidgets import QMessageBox

from pdf_doc_manager.application.backup_service import BackupError, BackupService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import FileSyncState, ReviewStatus
from pdf_doc_manager.domain.models import (
    DocumentRecord,
    OcrCacheEntry,
    Project,
    WatchedFolder,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
    OcrRepository,
    ProjectRepository,
)
from pdf_doc_manager.ui.views.settings_view import SettingsView


def _make_sample_pdf(path: Path, text: str) -> str:
    img = Image.new("RGB", (600, 300), color="white")
    draw = ImageDraw.Draw(img)
    draw.text((20, 40), text, fill="black")
    img.save(path, "PDF", resolution=150.0)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _init_env(tmp_path: Path, name: str = "app") -> tuple[AppConfig, DatabaseManager]:
    cfg = AppConfig.create(base_dir=tmp_path / name)
    cfg.ocr.language = "vie+eng"
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    return cfg, db


def test_backup_and_restore_empty_database(tmp_path: Path) -> None:
    cfg, db = _init_env(tmp_path, "empty_app")
    try:
        svc = BackupService(db, cfg)
        zip_path = tmp_path / "empty_backup.zip"
        res = svc.create_backup(zip_path)
        assert res.zip_path.is_file()
        assert res.manifest.counts["documents"] == 0
        assert res.manifest.db_integrity == ["ok"]

        ver = svc.verify_backup(zip_path)
        assert ver.is_valid is True
        assert ver.schema_compatible is True

        rres = svc.restore_backup(zip_path, pre_restore_backup_dir=tmp_path / "safety")
        assert rres.integrity_ok is True
        assert rres.fts5_ok is True
        assert rres.pre_restore_backup_path.is_file()
    finally:
        db.close()


def test_backup_and_restore_full_wal_data_fidelity_and_pdf_untouched(tmp_path: Path) -> None:
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    pdf_path = pdf_dir / "cv_01.pdf"
    pdf_sha_before = _make_sample_pdf(pdf_path, "Cong van 123/BGTVT")

    cfg, db = _init_env(tmp_path, "full_app")
    try:
        folder_id = FolderRepository(db).ensure_folder(
            WatchedFolder(path=str(pdf_dir), display_name="Thu muc test")
        ).id
        assert folder_id is not None
        proj_id = ProjectRepository(db).upsert_project(
            Project(code="DS-TN", name="Duong sat Thong nhat")
        )
        doc_repo = DocumentRepository(db)
        doc_id = doc_repo.upsert_document(
            DocumentRecord(
                folder_id=folder_id,
                file_path=str(pdf_path),
                folder_path=str(pdf_dir),
                relative_path=pdf_path.name,
                file_name=pdf_path.name,
                file_size=pdf_path.stat().st_size,
                mtime_ns=pdf_path.stat().st_mtime_ns,
                sha256=pdf_sha_before,
                file_sync_state=FileSyncState.READY,
                doc_number="123/QD-BGTVT",
                doc_type="Quyet dinh",
                summary="Phe duyet du an giai doan 1",
                recipients_to="Cuc Quan ly xay dung",
                project_id=proj_id,
                review_status=ReviewStatus.NEEDS_REVIEW,
            )
        )
        ocr_repo = OcrRepository(db)
        ocr_repo.put_cache(
            OcrCacheEntry(
                cache_key="cache_key_1",
                file_sha256=pdf_sha_before,
                page_number=1,
                engine="tesseract",
                engine_version="5.5.3",
                language="vie+eng",
                dpi=300,
                preprocessing_signature="default",
                ocr_config_signature="default",
                ocr_text="Trang 1 cache OCR",
                mean_confidence=0.91,
            )
        )
        review_svc = ReviewService(db)
        review_svc.edit_field(doc_id, "summary", "Trich yeu da chinh sua", lock=True)
        review_svc.mark_verified(doc_id)

        SettingsService(db, cfg).set_ui_setting("font_size_pt", 11)

        # Ensure WAL mode is active
        assert db.get_pragma_status()["journal_mode"] == "wal"

        bkp_svc = BackupService(db, cfg)
        backup_zip = tmp_path / "backups" / "full_snapshot.zip"
        res = bkp_svc.create_backup(backup_zip, note="Truoc khi nang cap")
        assert res.manifest.counts["documents"] == 1
        assert res.manifest.counts["ocr_cache"] == 1
        assert res.manifest.counts["document_audit_logs"] >= 2
        assert res.manifest.config_included is True
        assert any("PDF" in ex for ex in res.manifest.excluded_items)

        # Mutate live database & config AFTER backup
        review_svc.edit_field(doc_id, "summary", "BI GHI DE SAU BACKUP", lock=False)
        doc_repo.upsert_document(
            DocumentRecord(
                folder_id=folder_id,
                file_path=str(pdf_dir / "extra_after.pdf"),
                folder_path=str(pdf_dir),
                relative_path="extra_after.pdf",
                file_name="extra_after.pdf",
                file_size=100,
                mtime_ns=123456,
                sha256="extrahash",
                file_sync_state=FileSyncState.READY,
            )
        )
        cfg.ocr.language = "eng"
        cfg.save()
        _, total_before_restore = doc_repo.query_documents({})
        assert total_before_restore == 2

        # Restore backup
        rres = bkp_svc.restore_backup(backup_zip, pre_restore_backup_dir=tmp_path / "safety")
        assert rres.integrity_ok is True
        assert rres.fts5_ok is True
        assert rres.restored_config is True
        assert rres.pre_restore_backup_path.is_file()

        # Verify exact state restored
        restored_docs, total_after_restore = doc_repo.query_documents({})
        assert total_after_restore == 1
        assert len(restored_docs) == 1
        rdoc = doc_repo.get_by_id(doc_id)
        assert rdoc is not None
        assert rdoc.summary == "Trich yeu da chinh sua"
        assert "summary" in rdoc.locked_fields
        assert rdoc.review_status == ReviewStatus.HUMAN_VERIFIED
        assert ocr_repo.get_cache("cache_key_1") is not None
        assert cfg.ocr.language == "vie+eng"
        assert SettingsService(db, cfg).get_ui_setting("font_size_pt") == 11
        assert db.check_integrity() == (True, ["ok"])

        # Source PDF completely untouched
        assert hashlib.sha256(pdf_path.read_bytes()).hexdigest() == pdf_sha_before
    finally:
        db.close()


def test_backup_rejects_corrupt_tampered_and_incompatible_archives(tmp_path: Path) -> None:
    cfg, db = _init_env(tmp_path, "sec_app")
    try:
        svc = BackupService(db, cfg)
        valid_zip = svc.create_backup(tmp_path / "valid.zip").zip_path

        # 1. Non-existent or non-zip file
        bad_zip = tmp_path / "not_a_zip.zip"
        bad_zip.write_text("corrupt data", encoding="utf-8")
        assert svc.verify_backup(bad_zip).is_valid is False
        with pytest.raises(BackupError):
            svc.restore_backup(bad_zip)

        # 2. Tampered SHA-256 in manifest
        tampered_zip = tmp_path / "tampered.zip"
        with zipfile.ZipFile(valid_zip, "r") as zin, zipfile.ZipFile(tampered_zip, "w") as zout:
            manifest = json.loads(zin.read("manifest.json").decode("utf-8"))
            manifest["db_sha256"] = "0" * 64
            zout.writestr("manifest.json", json.dumps(manifest))
            zout.writestr("pdf_doc_manager.db", zin.read("pdf_doc_manager.db"))
        ver_tampered = svc.verify_backup(tampered_zip)
        assert ver_tampered.is_valid is False
        assert "SHA-256" in ver_tampered.error_message

        # 3. Future schema version incompatible
        future_zip = tmp_path / "future_schema.zip"
        with zipfile.ZipFile(valid_zip, "r") as zin, zipfile.ZipFile(future_zip, "w") as zout:
            manifest = json.loads(zin.read("manifest.json").decode("utf-8"))
            manifest["highest_schema_version"] = "999"
            zout.writestr("manifest.json", json.dumps(manifest))
            zout.writestr("pdf_doc_manager.db", zin.read("pdf_doc_manager.db"))
        ver_future = svc.verify_backup(future_zip)
        assert ver_future.is_valid is False
        assert ver_future.schema_compatible is False

        # 4. Path traversal inside ZIP
        slip_zip = tmp_path / "slip.zip"
        with zipfile.ZipFile(slip_zip, "w") as zout:
            zout.writestr("../../evil.txt", "bad")
        assert svc.verify_backup(slip_zip).is_valid is False

        # 5. Unwritable target path (directory instead of zip file)
        dir_target = tmp_path / "existing_dir"
        dir_target.mkdir()
        with pytest.raises(BackupError):
            svc.create_backup(dir_target)
    finally:
        db.close()


def test_settings_view_backup_restore_ui_and_busy_guard(
    tmp_path: Path, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, db = _init_env(tmp_path, "ui_bkp")
    try:
        settings_svc = SettingsService(db, cfg)
        backup_svc = BackupService(db, cfg)
        busy = {"flag": True}
        view = SettingsView(
            settings_svc,
            backup_service=backup_svc,
            is_busy_provider=lambda: busy["flag"],
        )
        qtbot.addWidget(view)

        assert view.btn_create_backup.isEnabled()
        assert view.btn_verify_backup.isEnabled()
        assert view.btn_restore_backup.isEnabled()

        warned: list[str] = []
        monkeypatch.setattr(
            QMessageBox,
            "warning",
            lambda _parent, title, text, *_args: (
                warned.append(title),
                QMessageBox.StandardButton.No,
            )[1],
        )
        view.btn_restore_backup.click()
        assert warned == ["Đang có tác vụ nền"]
    finally:
        db.close()
