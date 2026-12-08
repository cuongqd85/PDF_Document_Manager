"""Phase 6 final QA checks: versioning, frozen paths, crash hooks, UI polish, and E2E flow."""

from __future__ import annotations

import hashlib
import logging
import sys
import tomllib
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from PySide6.QtWidgets import QGridLayout

from pdf_doc_manager import app as app_mod
from pdf_doc_manager import config as config_mod
from pdf_doc_manager.application.backup_service import BackupService
from pdf_doc_manager.application.excel_export_service import (
    ExcelExportRequest,
    ExcelExportService,
)
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.constants import APP_VERSION
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.migrator import resolve_migrations_dir
from pdf_doc_manager.infrastructure.extraction.normalizer import dictionaries_dir
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine
from pdf_doc_manager.logging_setup import install_exception_hooks, shutdown_logging
from pdf_doc_manager.ui.main_window import MainWindow


def test_app_version_unified_to_1_0_0() -> None:
    assert APP_VERSION == "1.4.14"
    pyproject_path = Path(__file__).resolve().parents[2] / "pyproject.toml"
    parsed = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    assert parsed["project"]["version"] == "1.4.14"


def test_frozen_path_resolution_for_resources_migrations_and_tesseract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_dir = tmp_path / "portable_dist"
    internal_dir = app_dir / "_internal"
    (app_dir / "resources" / "dictionaries").mkdir(parents=True)
    (app_dir / "resources" / "tesseract" / "tessdata").mkdir(parents=True)
    bundled_exe = app_dir / "resources" / "tesseract" / "tesseract.exe"
    bundled_exe.write_bytes(b"MZ")
    mig_dir = internal_dir / "pdf_doc_manager" / "infrastructure" / "db" / "migrations"
    mig_dir.mkdir(parents=True)
    fake_app_exe = app_dir / "PDFDocumentManager.exe"
    fake_app_exe.write_bytes(b"MZ")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_app_exe), raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal_dir), raising=False)

    assert config_mod.detect_project_root() == app_dir.resolve()
    assert config_mod.detect_resource_root() == (app_dir / "resources").resolve()
    assert dictionaries_dir() == (app_dir / "resources" / "dictionaries").resolve()

    eng = TesseractOcrEngine()
    assert eng._resolve_executable() == bundled_exe.resolve()
    assert eng._resolve_tessdata_dir(bundled_exe) == (
        app_dir / "resources" / "tesseract" / "tessdata"
    ).resolve()
    assert resolve_migrations_dir(None).is_dir()


def test_global_exception_hook_logs_unhandled_crash_to_error_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "excepthook", lambda *_a: None)
    cfg = config_mod.AppConfig.create(base_dir=tmp_path / "crash_test")
    cfg.logging.console_output = False
    try:
        with app_mod.bootstrap_app(cfg, init_db=True) as ctx:
            install_exception_hooks(ctx.logger)
            try:
                raise RuntimeError("Simulated unhandled crash")
            except RuntimeError as exc:
                sys.excepthook(type(exc), exc, exc.__traceback__)
        error_text = cfg.paths.error_log_path.read_text(encoding="utf-8")
        assert "Simulated unhandled crash" in error_text
        assert "RuntimeError" in error_text
    finally:
        shutdown_logging()
        logging.getLogger("pdf_doc_manager").handlers.clear()


@pytest.mark.parametrize("width,height", [(1366, 768), (1920, 1080)])
def test_main_window_all_7_screens_and_review_grid_at_resolutions(
    tmp_path: Path, qtbot, width: int, height: int
) -> None:
    cfg = config_mod.AppConfig.create(base_dir=tmp_path / f"ui_{width}_{height}")
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    try:
        win = MainWindow(db, cfg)
        qtbot.addWidget(win)
        win.resize(width, height)
        win.show()
        qtbot.wait(30)

        for idx in (
            win.IDX_DASHBOARD,
            win.IDX_DOCUMENTS,
            win.IDX_SEARCH,
            win.IDX_REVIEW,
            win.IDX_FOLDERS,
            win.IDX_STATS,
            win.IDX_SETTINGS,
        ):
            win.navigate_to(idx)
            assert win.stack.currentIndex() == idx

        # Verify ReviewView uses compact 2x2 grid for action buttons (no horizontal clipping at 1366x768)
        review = win.review_view
        right_layout = review.btn_save.parentWidget().layout()
        grids = [
            right_layout.itemAt(i).layout()
            for i in range(right_layout.count())
            if isinstance(right_layout.itemAt(i).layout(), QGridLayout)
        ]
        assert grids, "Expected compact QGridLayout for ReviewView action buttons"
        assert grids[0].indexOf(review.btn_save) >= 0
        assert grids[0].indexOf(review.btn_reextract) >= 0
        win.close()
    finally:
        db.close()


def test_end_to_end_offline_qa_pipeline_backup_export_restore(tmp_path: Path) -> None:
    pdf_dir = tmp_path / "docs"
    pdf_dir.mkdir()
    pdf_path = pdf_dir / "qd_05.pdf"
    img = Image.new("RGB", (800, 400), color="white")
    draw = ImageDraw.Draw(img)
    draw.text((20, 40), "QUYET DINH\nSo: 05/QD-BQLDA", fill="black")
    img.save(pdf_path, "PDF", resolution=150.0)
    sha_before = hashlib.sha256(pdf_path.read_bytes()).hexdigest()

    cfg = config_mod.AppConfig.create(base_dir=tmp_path / "e2e")
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    try:
        scan_job = ScanService(db).scan_folder_path(pdf_dir)
        assert scan_job.new_files == 1

        ext_svc = ExtractionService(db)
        outcomes = ext_svc.extract_folder(scan_job.folder_id)
        assert len(outcomes) == 1
        doc_id = outcomes[0][0]

        rev = ReviewService(db)
        rev.edit_field(doc_id, "doc_number", "05/QD-BQLDA", lock=True)
        rev.mark_verified(doc_id)

        xlsx_path = tmp_path / "export.xlsx"
        ex_res = ExcelExportService(db).export(
            ExcelExportRequest(output_path=xlsx_path, export_all=True)
        )
        assert ex_res.output_path.is_file()
        assert ex_res.exported_count == 1

        bkp = BackupService(db, cfg)
        zip_path = tmp_path / "qa_backup.zip"
        bkp_res = bkp.create_backup(zip_path)
        assert bkp.verify_backup(bkp_res.zip_path).is_valid is True

        rres = bkp.restore_backup(zip_path)
        assert rres.integrity_ok is True
        assert rres.fts5_ok is True
        assert db.check_integrity() == (True, ["ok"])
        assert hashlib.sha256(pdf_path.read_bytes()).hexdigest() == sha_before
    finally:
        db.close()
