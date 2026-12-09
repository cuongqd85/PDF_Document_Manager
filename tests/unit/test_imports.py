"""Unit tests for package imports and layered architecture boundaries."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path


def test_core_modules_importable() -> None:
    module_names = [
        "pdf_doc_manager",
        "pdf_doc_manager.app",
        "pdf_doc_manager.config",
        "pdf_doc_manager.constants",
        "pdf_doc_manager.logging_setup",
        "pdf_doc_manager.domain",
        "pdf_doc_manager.domain.enums",
        "pdf_doc_manager.domain.models",
        "pdf_doc_manager.domain.interfaces",
        "pdf_doc_manager.domain.confidence",
        "pdf_doc_manager.domain.validation",
        "pdf_doc_manager.application.scan_service",
        "pdf_doc_manager.application.ocr_service",
        "pdf_doc_manager.application.ocr_validation",
        "pdf_doc_manager.application.extraction_service",
        "pdf_doc_manager.application.main_doc_ocr_orchestrator",
        "pdf_doc_manager.application.document_service",
        "pdf_doc_manager.application.review_service",
        "pdf_doc_manager.application.search_service",
        "pdf_doc_manager.application.stats_service",
        "pdf_doc_manager.application.folder_service",
        "pdf_doc_manager.application.settings_service",
        "pdf_doc_manager.application.excel_export_service",
        "pdf_doc_manager.application.backup_service",
        "pdf_doc_manager.infrastructure",
        "pdf_doc_manager.infrastructure.concurrency",
        "pdf_doc_manager.infrastructure.security",
        "pdf_doc_manager.infrastructure.security.crypto_store",
        "pdf_doc_manager.infrastructure.db",
        "pdf_doc_manager.infrastructure.db.connection",
        "pdf_doc_manager.infrastructure.db.migrator",
        "pdf_doc_manager.infrastructure.db.repositories",
        "pdf_doc_manager.infrastructure.db.repositories.document_repo",
        "pdf_doc_manager.infrastructure.db.repositories.folder_repo",
        "pdf_doc_manager.infrastructure.db.repositories.project_repo",
        "pdf_doc_manager.infrastructure.db.repositories.audit_repo",
        "pdf_doc_manager.infrastructure.db.repositories.job_repo",
        "pdf_doc_manager.infrastructure.db.repositories.ocr_repo",
        "pdf_doc_manager.infrastructure.ocr.factory",
        "pdf_doc_manager.infrastructure.ocr.tesseract_engine",
        "pdf_doc_manager.infrastructure.ocr.preprocessor",
        "pdf_doc_manager.infrastructure.ocr.quality_checker",
        "pdf_doc_manager.infrastructure.ocr.cache",
        "pdf_doc_manager.infrastructure.ocr.pipeline",
        "pdf_doc_manager.infrastructure.ocr.header_ocr_analyzer",
        "pdf_doc_manager.infrastructure.extraction",
        "pdf_doc_manager.infrastructure.extraction.normalizer",
        "pdf_doc_manager.infrastructure.extraction.layout_zones",
        "pdf_doc_manager.infrastructure.extraction.doc_number_parser",
        "pdf_doc_manager.infrastructure.extraction.header_field_gate",
        "pdf_doc_manager.infrastructure.extraction.date_parser",
        "pdf_doc_manager.infrastructure.extraction.doc_type_classifier",
        "pdf_doc_manager.infrastructure.extraction.issuer_parser",
        "pdf_doc_manager.infrastructure.extraction.signer_parser",
        "pdf_doc_manager.infrastructure.extraction.summary_parser",
        "pdf_doc_manager.infrastructure.extraction.recipients_parser",
        "pdf_doc_manager.infrastructure.extraction.project_matcher",
        "pdf_doc_manager.infrastructure.extraction.dossier_group_classifier",
        "pdf_doc_manager.infrastructure.extraction.main_document_boundary_detector",
        "pdf_doc_manager.infrastructure.extraction.non_admin_filter",
        "pdf_doc_manager.infrastructure.extraction.pipeline",
        "pdf_doc_manager.infrastructure.ai",
        "pdf_doc_manager.infrastructure.ai.gemini_vision_client",
        "pdf_doc_manager.infrastructure.pdf.factory",
        "pdf_doc_manager.infrastructure.pdf.pypdfium2_engine",
        "pdf_doc_manager.infrastructure.pdf.text_quality",
        "pdf_doc_manager.infrastructure.watcher.win_fs_utils",
        "pdf_doc_manager.infrastructure.watcher.file_readiness",
        "pdf_doc_manager.infrastructure.watcher.fingerprint",
        "pdf_doc_manager.infrastructure.watcher.scanner",
        "pdf_doc_manager.infrastructure.export",
        "pdf_doc_manager.infrastructure.export.cell_sanitizer",
        "pdf_doc_manager.infrastructure.export.hyperlink_builder",
        "pdf_doc_manager.infrastructure.export.excel_exporter",
        "pdf_doc_manager.ui",
        "pdf_doc_manager.ui.labels_vi",
        "pdf_doc_manager.ui.theme",
        "pdf_doc_manager.ui.main_window",
        "pdf_doc_manager.ui.models.document_table_model",
        "pdf_doc_manager.ui.workers.job_manager",
        "pdf_doc_manager.ui.workers.export_worker",
        "pdf_doc_manager.ui.widgets.kpi_card",
        "pdf_doc_manager.ui.widgets.bar_chart",
        "pdf_doc_manager.ui.widgets.pdf_viewer",
        "pdf_doc_manager.ui.widgets.job_progress_panel",
        "pdf_doc_manager.ui.views.dashboard_view",
        "pdf_doc_manager.ui.views.documents_view",
        "pdf_doc_manager.ui.views.search_view",
        "pdf_doc_manager.ui.views.document_detail_dialog",
        "pdf_doc_manager.ui.views.export_excel_dialog",
        "pdf_doc_manager.ui.views.review_view",
        "pdf_doc_manager.ui.views.folders_view",
        "pdf_doc_manager.ui.views.statistics_view",
        "pdf_doc_manager.ui.views.settings_view",
    ]
    for name in module_names:
        mod = importlib.import_module(name)
        assert mod is not None


def test_domain_layer_has_no_outer_layer_imports() -> None:
    domain_dir = (
        Path(__file__).resolve().parents[2] / "src" / "pdf_doc_manager" / "domain"
    )
    forbidden_prefixes = (
        "pdf_doc_manager.infrastructure",
        "pdf_doc_manager.application",
        "pdf_doc_manager.ui",
    )
    for py_file in domain_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden_prefixes), (
                        f"Domain file {py_file.name} must not import {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden_prefixes), (
                    f"Domain file {py_file.name} must not import from {node.module}"
                )


def test_application_layer_has_no_ui_or_qt_imports() -> None:
    app_dir = (
        Path(__file__).resolve().parents[2] / "src" / "pdf_doc_manager" / "application"
    )
    forbidden_prefixes = ("PySide6", "pdf_doc_manager.ui")
    for py_file in app_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden_prefixes), (
                        f"Application file {py_file.name} must not import {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden_prefixes), (
                    f"Application file {py_file.name} must not import from {node.module}"
                )


def test_ui_layer_has_no_direct_sqlite_imports() -> None:
    ui_dir = Path(__file__).resolve().parents[2] / "src" / "pdf_doc_manager" / "ui"
    for py_file in ui_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "sqlite3", (
                        f"UI file {py_file.name} must not import sqlite3 directly"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("sqlite3"), (
                    f"UI file {py_file.name} must not import from sqlite3"
                )


def test_project_is_100_percent_offline_no_network_imports() -> None:
    src_root = Path(__file__).resolve().parents[2] / "src" / "pdf_doc_manager"
    ai_dir = src_root / "infrastructure" / "ai"
    updater_file = src_root / "core" / "updater.py"
    win_ctx_file = src_root / "infrastructure" / "watcher" / "win_context_menu.py"
    forbidden = ("requests", "httpx", "aiohttp", "urllib.request", "urllib3", "socket")
    for py_file in src_root.rglob("*.py"):
        # Optional Gemini Vision AI client & explicit user-triggered GitHub Releases updater
        if ai_dir in py_file.parents or py_file.resolve() == updater_file.resolve():
            continue
        # Local 127.0.0.1 loopback IPC for coalescing multi-file Windows Explorer context-menu launches
        is_local_ipc = py_file.resolve() == win_ctx_file.resolve()
        file_forbidden = (
            ("requests", "httpx", "aiohttp", "urllib.request", "urllib3")
            if is_local_ipc
            else forbidden
        )
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(file_forbidden), (
                        f"Network import {alias.name} forbidden outside infrastructure/ai ({py_file.name})"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(file_forbidden), (
                    f"Network import {node.module} forbidden outside infrastructure/ai ({py_file.name})"
                )
