"""Comprehensive v1.3.2 Security, Concurrency, DPAPI/CNG, and Edge-Case Regression Suite.

Covers all 20 review-mandated test scenarios from opus_plan_review.md plus core P0/P1/P2 invariants.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
import zipfile
from datetime import date
from pathlib import Path
from typing import Any

import openpyxl
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from pdf_doc_manager.application.excel_export_service import (
    ExcelExportRequest,
    ExcelExportService,
)
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.folder_watcher_service import default_excel_row_writer
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AiConfig, AiProviderEntry, AppConfig
from pdf_doc_manager.constants import APP_VERSION, OFFLINE_POLICY_DEFER_AI
from pdf_doc_manager.core.updater import (
    GitHubUpdater,
    ReleaseInfo,
    UpdateApplyResult,
    UpdateIntegrityError,
    UpdateLaunchError,
    assert_allowed_update_url,
    extract_update_archive,
    is_safe_zip_member,
    launch_update_script,
    resolve_expected_sha256,
)
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import DocumentRecord, PageContent, WatchedFolder
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    GeminiApiError,
    GeminiVisionClient,
)
from pdf_doc_manager.infrastructure.concurrency import SharedWorkerPoolManager
from pdf_doc_manager.infrastructure.db.connection import (
    DatabaseBusyError,
    DatabaseClosedError,
    DatabaseManager,
)
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
)
from pdf_doc_manager.infrastructure.extraction.header_field_gate import (
    Tier1Verdict,
    has_blank_issue_date,
    is_plausible_issue_date,
)
from pdf_doc_manager.infrastructure.ocr.winrt_engine import _run_async, close_all_winrt_loops
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine
from pdf_doc_manager.infrastructure.security.crypto_store import (
    BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO,
    DPAPI_PREFIX,
    PDMCFG_FORMAT,
    PdmcfgAuthError,
    aes_gcm_decrypt,
    aes_gcm_encrypt,
    decrypt_config_bundle,
    dpapi_protect_str,
    dpapi_unprotect_str,
    encrypt_config_bundle,
)
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.about_view import AppUpdateDialog
from pdf_doc_manager.ui.views.settings_view import SettingsView
from tests.fixtures.pdf_factory import create_text_pdf


# ===========================================================================
# P0.1 — Header Field Gate & Tier1Verdict (P0.1-A, P0.1-B, P0.1-C, P0.1-D)
# ===========================================================================
def test_p01a_blank_issue_date_collapsed_spaces_and_implausible_date() -> None:
    assert has_blank_issue_date("Hà Nội, ngày tháng 05 năm 2026\nSố: 12/QĐ-UBND") is True
    assert has_blank_issue_date("Ha Noi, ngay ... thang 05 nam 2026") is True
    assert has_blank_issue_date("Hà Nội, ngày 15 tháng 05 năm 2026") is False

    assert is_plausible_issue_date("2026-05-15", today=date(2026, 12, 6)) is True
    assert is_plausible_issue_date("1900-01-01", today=date(2026, 12, 6)) is False
    assert is_plausible_issue_date("2099-01-01", today=date(2026, 12, 6)) is False

    doc = DocumentRecord(
        id=1,
        folder_id=1,
        file_path="dummy.pdf",
        folder_path=".",
        relative_path="dummy.pdf",
        file_name="dummy.pdf",
        file_size=100,
        mtime_ns=1,
        sha256="a" * 64,
        pdf_type=PdfType.TEXT,
        needs_ocr=False,
        file_sync_state=FileSyncState.READY,
    )
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI\n"
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Số: 125/QĐ-UBND\n"
                "Hà Nội, ngày tháng 05 năm 2026\n"
                "QUYẾT ĐỊNH phê duyệt dự án."
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    verdict, reasons = ExtractionService._evaluate_tier1(doc, pages, Pypdfium2Engine())
    assert verdict is Tier1Verdict.NEEDS_HEADER_RECOVERY
    assert "BLANK_ISSUE_DATE" in reasons


def test_p01b_non_admin_clean_text_default_native_and_opt_in_vision(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    docs_dir = tmp_path / "cad_and_admin"
    docs_dir.mkdir()

    # Clean UTF-8 non-administrative technical text (NO ND30 markers)
    cad_pdf = create_text_pdf(
        docs_dir / "ThuyetMinh_KetCau_Cau.pdf",
        [
            [
                "STRUCTURAL CALCULATION REPORT BRIDGE GIRDER",
                "Bridge Span Length 42m Prestressed Concrete Beam",
                "Design Load HL93 Concrete Grade C45 Steel Fy 400 MPa",
                "Drawing Sheet S-102 Revision B Approved Engineering Team",
            ]
        ],
    )
    # Clean UTF-8 PDF with Quốc hiệu but missing Số: -> MUST be NEEDS_HEADER_RECOVERY
    missing_num_pdf = create_text_pdf(
        docs_dir / "QuocHieu_ThieuSo.pdf",
        [
            [
                "UY BAN NHAN DAN TINH BAC NINH",
                "CONG HOA XA HOI CHU NGHIA VIET NAM",
                "Doc lap - Tu do - Hanh phuc",
                "Bac Ninh, ngay 12 thang 05 nam 2026",
                "QUYET DINH phe duyet du an giao thong trong diem.",
            ]
        ],
    )

    ScanService(initialized_db).scan_folder_path(docs_dir)
    repo = DocumentRepository(initialized_db)
    d_cad = repo.get_by_path(str(cad_pdf.resolve()))
    d_miss = repo.get_by_path(str(missing_num_pdf.resolve()))
    assert d_cad and d_cad.id and d_miss and d_miss.id

    # 1. Verify Quốc hiệu without Số: is NEEDS_HEADER_RECOVERY (NOT NON_ADMIN_NATIVE)
    miss_verdict, _ = ExtractionService._evaluate_tier1(
        d_miss, repo.get_pages(d_miss.id), Pypdfium2Engine()
    )
    assert miss_verdict is Tier1Verdict.NEEDS_HEADER_RECOVERY

    # 2. Default route_non_admin_text_to_vision=False + offline DEFER_AI -> 0 AI calls, NOT in ai_pending_queue
    ai_calls = {"count": 0}

    def offline_http(*_a: Any, **_kw: Any) -> tuple[int, str]:
        ai_calls["count"] += 1
        raise GeminiApiError("Network unreachable")

    ai_cfg_off = AiConfig(
        enabled=True,
        api_keys=["test-key"],
        offline_policy=OFFLINE_POLICY_DEFER_AI,
        route_non_admin_text_to_vision=False,
    )
    client_offline = GeminiVisionClient(ai_cfg_off, http_post=offline_http)
    ext_svc = ExtractionService(initialized_db)
    ext_svc.extract_document_with_main_doc_ocr(
        d_cad.id,
        ocr_config=tmp_config.ocr,
        ai_config=ai_cfg_off,
        ai_client=client_offline,
    )
    assert ai_calls["count"] == 0
    with initialized_db.read_connection() as conn:
        pending_cnt = conn.execute(
            "SELECT count(*) FROM ai_pending_queue WHERE document_id = ?", (d_cad.id,)
        ).fetchone()[0]
    assert pending_cnt == 0
    saved_cad = repo.get_by_id(d_cad.id)
    assert saved_cad is not None
    assert "TIER1_NON_ADMIN_NATIVE" in saved_cad.review_reasons

    # 3. Same PDF with route_non_admin_text_to_vision=True -> calls Tier 2 AI exactly once
    def ok_http(*_a: Any, **_kw: Any) -> tuple[int, str]:
        ai_calls["count"] += 1
        body = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "is_administrative_document": True,
                                        "doc_number": "S-102",
                                        "issue_date": "2026-05-12",
                                        "doc_type": "Bản vẽ",
                                        "issuer_name": "Tư vấn thiết kế cầu",
                                        "summary": "Thuyết minh tính toán kết cấu cầu",
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }
        return 200, json.dumps(body)

    ai_cfg_on = AiConfig(
        enabled=True,
        api_keys=["test-key"],
        route_non_admin_text_to_vision=True,
    )
    client_ok = GeminiVisionClient(ai_cfg_on, http_post=ok_http)
    ext_svc.extract_document_with_main_doc_ocr(
        d_cad.id,
        ocr_config=tmp_config.ocr,
        ai_config=ai_cfg_on,
        ai_client=client_ok,
        force_reextract=True,
    )
    assert ai_calls["count"] == 1


def test_p01b_config_v131_migration_and_settings_checkbox(
    tmp_path: Path,
    qtbot,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_dir = tmp_path / "legacy_v131"
    cfg_dir.mkdir()
    # v1.3.1 config.json without route_non_admin_text_to_vision
    (cfg_dir / "config.json").write_text(
        json.dumps({"app_version": "1.3.1", "ai": {"enabled": True, "api_keys": []}}),
        encoding="utf-8",
    )
    loaded = AppConfig.load(base_dir=cfg_dir, portable=True)
    assert loaded.ai.route_non_admin_text_to_vision is False

    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)
    svc = SettingsService(initialized_db, loaded)
    view = SettingsView(svc)
    qtbot.addWidget(view)
    assert view.chk_route_non_admin_vision.isChecked() is False
    view.chk_route_non_admin_vision.setChecked(True)
    view._save_settings()

    reloaded = AppConfig.load(base_dir=cfg_dir, portable=True)
    assert reloaded.ai.route_non_admin_text_to_vision is True


# ===========================================================================
# P0.2 — Hardened Updater (SHA-256, Windows ZIP safety, PS Launcher & Handshake)
# ===========================================================================
def test_p02f_conflicting_digest_and_sha256sums_fails_before_download(tmp_path: Path) -> None:
    dl_called = {"count": 0}

    def forbid_dl(*_a: Any, **_kw: Any) -> Path:
        dl_called["count"] += 1
        raise AssertionError("Download must NOT start when digest conflicts with SHA256SUMS")

    rel = ReleaseInfo(
        tag_name="v1.3.2",
        version="1.3.2",
        title="v1.3.2",
        body="",
        html_url="https://github.com/cuongqd85/PDF_Document_Manager/releases/tag/v1.3.2",
        portable_zip_name="PDF_Document_Manager_v1.3.2_Portable.zip",
        portable_zip_url="https://github.com/cuongqd85/PDF_Document_Manager/releases/download/v1.3.2/PDF_Document_Manager_v1.3.2_Portable.zip",
        portable_zip_digest="sha256:" + ("a" * 64),
        sha256_asset_url="https://github.com/cuongqd85/PDF_Document_Manager/releases/download/v1.3.2/SHA256SUMS_v1.3.2.txt",
    )
    updater = GitHubUpdater(
        http_get_text=lambda _u, _t: ("b" * 64) + "  PDF_Document_Manager_v1.3.2_Portable.zip\n",
        download_fn=forbid_dl,
    )
    with pytest.raises(UpdateIntegrityError):
        updater.download_release_zip(rel, tmp_path / "dl", require_sha256=True)
    assert dl_called["count"] == 0

    # Verify new GitHub asset redirect host is allowed and unknown host is rejected
    assert_allowed_update_url(
        "https://release-assets.githubusercontent.com/github-production-release-asset/1/2"
    )
    with pytest.raises(UpdateIntegrityError):
        assert_allowed_update_url("https://evil.example.com/payload.zip")


def test_p02h_zip_blocks_windows_bypass_filenames(tmp_path: Path) -> None:
    for bad_name in (
        "config.json.",
        "config.json ",
        "CONFIG~1.JSO",
        "PDFDocumentManager.exe:x",
        "CON.txt",
        "../escape.dll",
    ):
        assert is_safe_zip_member(bad_name) is False

    zip_path = tmp_path / "malicious.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("config.json.", '{"hacked": true}')
        zf.writestr("config.json ", '{"hacked": true}')
        zf.writestr("CONFIG~1.JSO", '{"hacked": true}')
        zf.writestr("PDFDocumentManager.exe:x", b"ADS_PAYLOAD")
        zf.writestr("CON.txt", b"RESERVED")
        zf.writestr("../escape.dll", b"TRAVERSAL")
        zf.writestr("safe_readme.txt", b"SAFE")

    dest = tmp_path / "stage"
    res = extract_update_archive(zip_path, dest)
    assert res.ok is True
    assert res.extracted_files == ["safe_readme.txt"]
    assert not (dest / "config.json").exists()
    assert not (tmp_path / "escape.dll").exists()


def test_p02d_helper_launch_failure_does_not_quit_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance() or QApplication([])
    app_dir = tmp_path / "GuiFailApp"
    staging = app_dir / "_update_staging"
    staging.mkdir(parents=True)
    (staging / "apply_update.bat").write_text("@echo off\r\n", encoding="ascii")
    (staging / "apply_update.ps1").write_text("exit 1\r\n", encoding="ascii")
    (staging / "update_manifest.json").write_text("{}", encoding="ascii")

    class _DeadProc:
        returncode = 1

        def poll(self) -> int:
            return 1

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: _DeadProc())
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)

    quit_called = {"count": 0}
    monkeypatch.setattr(
        QApplication,
        "quit",
        staticmethod(lambda: quit_called.__setitem__("count", quit_called["count"] + 1)),
    )

    dlg = AppUpdateDialog(
        updater=GitHubUpdater(),
        current_version=APP_VERSION,
        app_dir=app_dir,
        auto_check=False,
        launch_helper=True,
    )
    dlg._on_apply_finished(
        UpdateApplyResult(
            ok=True,
            extracted_files=["PDFDocumentManager.exe"],
            staging_dir=staging,
            payload_root=staging,
            restart_script_path=staging / "apply_update.bat",
            message="Sẵn sàng",
        )
    )
    assert quit_called["count"] == 0
    assert dlg.btn_download_apply.isEnabled() is True


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell 5.1 integration test")
def test_p02ac_real_powershell_launch_with_special_chars_and_brackets(tmp_path: Path) -> None:
    app_dir = tmp_path / "Hồ sơ & Dự án (100%)" / "[App]"
    (app_dir / "_internal").mkdir(parents=True)
    (app_dir / "portable_data").mkdir(parents=True)
    (app_dir / "PDFDocumentManager.exe").write_bytes(b"OLD_EXE")
    (app_dir / "_internal" / "old.dll").write_bytes(b"OLD_DLL")
    (app_dir / "portable_data" / "config.json").write_text('{"keep": 1}', encoding="utf-8")

    zip_path = tmp_path / "PDF_Document_Manager_v1.3.2_Portable.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("PDF_Document_Manager_v1.3.2_Portable/PDFDocumentManager.exe", b"NEW_EXE_132")
        zf.writestr("PDF_Document_Manager_v1.3.2_Portable/_internal/new.dll", b"NEW_DLL_132")
        zf.writestr("PDF_Document_Manager_v1.3.2_Portable/docs/guide.txt", b"GUIDE_132")
        zf.writestr("PDF_Document_Manager_v1.3.2_Portable/portable_data/config.json", '{"wiped": true}')

    expected_hash = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    updater = GitHubUpdater()
    # Use a non-existent PID (999999) and omit relaunch exe execution by using a harmless .cmd marker
    res = updater.stage_update_and_build_restart_script(
        zip_path,
        app_dir,
        exe_name="marker_relaunch.cmd",
        current_pid=999999,
        expected_sha256=expected_hash,
        downloaded_zip_path=zip_path,
        launch_helper=False,
    )
    assert res.ok is True
    assert res.restart_script_path is not None

    # Launch REAL powershell.exe directly (no cmd.exe /c) on path containing '&', '(100%)', '[App]', Vietnamese
    proc = launch_update_script(res.restart_script_path, app_dir=app_dir, handshake_timeout_s=10.0)
    assert proc is not None
    rc = proc.wait(timeout=20)
    assert rc == 0
    assert (app_dir / "PDFDocumentManager.exe").read_bytes() == b"NEW_EXE_132"
    assert (app_dir / "_internal" / "new.dll").read_bytes() == b"NEW_DLL_132"
    assert (app_dir / "docs" / "guide.txt").read_bytes() == b"GUIDE_132"
    # portable_data MUST remain 100% untouched
    assert json.loads((app_dir / "portable_data" / "config.json").read_text(encoding="utf-8")) == {"keep": 1}


# ===========================================================================
# P0.3 — Safe Excel Export & Sanitizer (P0.3-A..F)
# ===========================================================================
def test_p03ab_watcher_and_exporter_escape_formulas_and_surrogates(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    # P0.3-A: Watcher row with formula-trigger filename "=SUM(1).pdf" & leading '-' summary
    watcher_xlsx = tmp_path / "watcher_safe.xlsx"
    evil_pdf = tmp_path / "=SUM(1).pdf"
    evil_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    wrote = default_excel_row_writer(
        watcher_xlsx,
        {
            "document_path": str(evil_pdf),
            "doc_number": "=1+1",
            "summary": "- Bổ sung hồ sơ đợt 1",
            "file_name": "=SUM(1).pdf",
            "folder_path": str(tmp_path),
            "page_count": 2,
            "review_status_vi": "Cần rà soát",
        },
    )
    assert wrote is True
    wb_w = openpyxl.load_workbook(watcher_xlsx, data_only=False)
    ws_w = wb_w.active
    assert ws_w.cell(2, 2).value == "=1+1"
    assert ws_w.cell(2, 2).data_type == "s"
    assert ws_w.cell(2, 2).quotePrefix is True
    assert ws_w.cell(2, 7).value == "- Bổ sung hồ sơ đợt 1"
    assert ws_w.cell(2, 7).data_type == "s"
    assert ws_w.cell(2, 7).quotePrefix is True
    assert ws_w.cell(2, 11).value == "=SUM(1).pdf"
    assert ws_w.cell(2, 11).data_type == "s"
    assert ws_w.cell(2, 11).quotePrefix is True
    wb_w.close()

    # P0.3-B/C/D: Full exporter directly with lone surrogate \ud800, \uffff, \x0c, full-width ＝, invisible prefix
    from pdf_doc_manager.infrastructure.export.excel_exporter import OpenPyxlExcelExporter

    doc_surrogate = DocumentRecord(
        id=1,
        folder_id=1,
        file_path=str(evil_pdf),
        folder_path=str(tmp_path),
        relative_path="=SUM(1).pdf",
        file_name="=SUM(1).pdf",
        file_size=10,
        mtime_ns=1,
        sha256="c" * 64,
        file_sync_state=FileSyncState.READY,
        doc_number="\ufeff+CMD('calc')",
        summary="Trích yếu có \ud800 surrogate và \uffff cùng \x0c form-feed",
        notes="\u3000\uff1dSUM(A1:A2)",
        review_status=ReviewStatus.AUTO_VERIFIED,
    )
    out_xlsx = tmp_path / "catalog_safe.xlsx"
    OpenPyxlExcelExporter().export([doc_surrogate], out_xlsx)
    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    ws = wb.active
    # Global workbook audit: ZERO cells outside pdf_link may ever have data_type == 'f'
    for r in range(1, ws.max_row + 1):
        for c in range(1, ws.max_column + 1):
            assert ws.cell(r, c).data_type != "f", f"Unexpected formula at ({r},{c})"
    assert "\ud800" not in str(ws.cell(2, 7).value)
    assert "\uffff" not in str(ws.cell(2, 7).value)
    assert "\x0c" not in str(ws.cell(2, 7).value)
    assert ws.cell(2, 2).quotePrefix is True   # \ufeff+CMD...
    assert ws.cell(2, 23).quotePrefix is True  # \u3000＝SUM...
    wb.close()


# ===========================================================================
# P1.1 — SharedWorkerPoolManager 3-Tier DAG & Bounded Shutdown
# ===========================================================================
def test_p11a_three_tier_b_workers_calling_winrt_inside_running_loop_no_deadlock() -> None:
    pool = SharedWorkerPoolManager(doc_workers=4, crop_workers=3)
    try:
        barrier = threading.Barrier(3)

        async def _inner_coro(idx: int) -> int:
            await asyncio.sleep(0.02)
            return idx * 10

        async def _outer_coro(idx: int) -> int:
            barrier.wait(timeout=3.0)
            # Called while an event loop IS running on Tier-B -> MUST route to Tier-C winrt
            return _run_async(_inner_coro(idx), pools=pool)

        def _crop_task(idx: int) -> int:
            return asyncio.run(_outer_coro(idx))

        t0 = time.monotonic()
        futs = [pool.submit_crop(_crop_task, i) for i in range(1, 4)]
        results = [f.result(timeout=5.0) for f in futs]
        elapsed = time.monotonic() - t0
        assert results == [10, 20, 30]
        assert elapsed < 5.0
    finally:
        assert pool.shutdown(timeout_s=5.0) is True
        close_all_winrt_loops()


def test_p11b_main_window_close_with_hanging_background_task_bounded(
    tmp_path: Path,
    qtbot,
    initialized_db: DatabaseManager,
) -> None:
    pool = SharedWorkerPoolManager(doc_workers=4, crop_workers=2)
    stop_event = threading.Event()

    def _slow_http_task() -> None:
        stop_event.wait(timeout=60.0)

    # Simulate an in-flight slow HTTP call submitted onto Tier-A
    pool.submit_doc(_slow_http_task, category="ai")

    cfg = AppConfig.create(base_dir=tmp_path / "win_shutdown", portable=False)
    win = MainWindow(initialized_db, cfg, pool_manager=pool, close_db_on_exit=False)
    qtbot.addWidget(win)
    win._force_quit = True

    t0 = time.monotonic()
    # Shutdown must complete within bounded timeout (~6s max, NOT 60s!)
    win._shutdown_background(close_db=False)
    elapsed = time.monotonic() - t0
    stop_event.set()
    assert elapsed < 10.0


# ===========================================================================
# P1.2 — DatabaseManager TLS, Reader Barrier, Zombie Handle & Terminal Close
# ===========================================================================
def test_p12b_read_nesting_transaction_concurrent_with_restore_no_deadlock(tmp_path: Path) -> None:
    db_path = tmp_path / "live.db"
    backup_path = tmp_path / "backup.db"
    db = DatabaseManager(db_path)
    db.initialize()
    db.backup_to(backup_path)

    in_read = threading.Event()
    errors: list[BaseException] = []

    def _reader_writer_thread() -> None:
        try:
            with db.read_connection() as rconn:
                rconn.execute("SELECT 1").fetchone()
                in_read.set()
                time.sleep(0.15)
                # Nested write transaction + nested read_connection inside active read_connection
                with db.transaction() as wconn:
                    wconn.execute(
                        "INSERT OR REPLACE INTO app_settings(key, value_json) VALUES ('k1', '\"v1\"')"
                    )
                    with db.read_connection() as rconn2:
                        rconn2.execute("SELECT count(*) FROM app_settings").fetchone()
        except BaseException as exc:
            errors.append(exc)

    t = threading.Thread(target=_reader_writer_thread)
    t.start()
    assert in_read.wait(timeout=3.0)

    # Concurrently restore while Thread X holds read_connection and transitions to transaction()
    db.replace_database_from(backup_path, quiesce_timeout_s=5.0)
    t.join(timeout=5.0)
    assert not t.is_alive()
    assert errors == []
    assert db.check_integrity() == (True, ["ok"])
    db.close(final=True)


def test_p12cd_open_cursor_outside_with_aborts_restore_and_preserves_db(tmp_path: Path) -> None:
    db_path = tmp_path / "zombie_test.db"
    backup_path = tmp_path / "zombie_backup.db"
    db = DatabaseManager(db_path)
    db.initialize()
    db.backup_to(backup_path)

    with db.transaction() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key, value_json) VALUES ('sentinel', '\"ORIGINAL\"')"
        )

    # Create an active un-exhausted cursor outside `with read_connection()` so WAL handle stays pinned
    with db.transaction() as conn:
        for i in range(50):
            conn.execute(
                "INSERT OR REPLACE INTO app_settings(key, value_json) VALUES (?, ?)",
                (f"row_{i}", f'"val_{i}"'),
            )
    with db.read_connection() as rconn:
        leaked_cursor = rconn.execute("SELECT key, value_json FROM app_settings")
        _first_row = leaked_cursor.fetchone()

    try:
        with pytest.raises(DatabaseBusyError):
            db.replace_database_from(backup_path, quiesce_timeout_s=2.0)

        # DB MUST remain open and original data intact after aborted restore!
        with db.read_connection() as check_conn:
            val = check_conn.execute(
                "SELECT value_json FROM app_settings WHERE key = 'sentinel'"
            ).fetchone()
            assert val is not None and val[0] == '"ORIGINAL"'
    finally:
        try:
            leaked_cursor.close()
        except sqlite3.Error:
            pass
        db.close(final=True)


def test_p12e_terminal_close_blocks_late_readers_and_clears_registry(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "final_close.db")
    db.initialize()
    with db.read_connection() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    assert len(db._live) == 1

    db.close(final=True)
    assert len(db._live) == 0
    with pytest.raises(DatabaseClosedError):
        with db.read_connection():
            pass


# ===========================================================================
# P2.1 & P2.2 — Windows DPAPI (foreign_blobs) & CNG AES-256-GCM (.pdmcfg)
# ===========================================================================
@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI & CNG tests")
def test_p21a_foreign_dpapi_blob_preserved_on_save_and_dpapi_roundtrip(tmp_path: Path) -> None:
    secret = "AIzaSy_TestRoundTrip_9876543210"
    tok = dpapi_protect_str(secret)
    assert tok.startswith(DPAPI_PREFIX)
    assert secret not in tok
    assert dpapi_unprotect_str(tok) == secret

    # Simulate USB config.json brought from PC-A with an undecryptable foreign DPAPI blob
    foreign_blob = DPAPI_PREFIX + base64.urlsafe_b64encode(b"FOREIGN_MACHINE_DPAPI_BYTES").decode("ascii").rstrip("=")
    cfg_dir = tmp_path / "usb_portable"
    cfg_dir.mkdir()
    (cfg_dir / "config.json").write_text(
        json.dumps(
            {
                "app_version": APP_VERSION,
                "ai": {
                    "enabled": True,
                    "api_keys": [foreign_blob],
                    "providers": [
                        {
                            "id": "groq",
                            "name": "Groq",
                            "base_url": "https://api.groq.com/openai/v1",
                            "model": "llama",
                            "api_keys": [foreign_blob],
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )

    loaded = AppConfig.load(base_dir=cfg_dir, portable=True)
    assert loaded.ai.api_keys == []
    assert loaded.undecryptable_key_count == 2
    # repr() MUST NOT leak plaintext secrets
    loaded.ai.api_keys.append("AIzaSy_PC_B_NewKey")
    assert "AIzaSy_PC_B_NewKey" not in repr(loaded.ai)

    # Save on PC-B -> PC-A's foreign_blob MUST still be preserved verbatim on disk!
    loaded.save()
    persisted = json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert foreign_blob in persisted["ai"]["api_keys"]
    assert "AIzaSy_PC_B_NewKey" not in json.dumps(persisted)
    assert len(persisted["ai"]["api_keys"]) == 2
    assert foreign_blob in persisted["ai"]["providers"][0]["api_keys"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows CNG AES-256-GCM tests")
def test_p22_cng_struct_size_auth_error_dos_guard_nfc_password_and_ssrf(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    # P2.2-A/B: exact x64 struct size & wrong tag raises PdmcfgAuthError (not CngError)
    expected_sz = 88 if ctypes.sizeof(ctypes.c_void_p) == 8 else 64
    assert ctypes.sizeof(BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO) == expected_sz

    key = b"\x11" * 32
    nonce = b"\x22" * 12
    aad = b'{"v":1}'
    ct, tag = aes_gcm_encrypt(key, nonce, b"hello-pdm", aad)
    assert aes_gcm_decrypt(key, nonce, ct, tag, aad) == b"hello-pdm"

    bad_tag = bytes([tag[0] ^ 0xFF]) + tag[1:]
    with pytest.raises(PdmcfgAuthError):
        aes_gcm_decrypt(key, nonce, ct, bad_tag, aad)

    # P2.2-D: Excessive iterations rejected in < 50ms BEFORE PBKDF2 runs
    dos_bundle = json.dumps(
        {
            "format": PDMCFG_FORMAT,
            "version": 1,
            "kdf": "pbkdf2-hmac-sha256",
            "iterations": 10**9,
            "cipher": "aes-256-gcm",
            "pw_norm": "NFC",
            "salt_b64": base64.b64encode(b"a" * 16).decode("ascii"),
            "nonce_b64": base64.b64encode(b"b" * 12).decode("ascii"),
            "tag_b64": base64.b64encode(b"c" * 16).decode("ascii"),
            "ciphertext_b64": base64.b64encode(b"d" * 16).decode("ascii"),
        }
    ).encode("utf-8")
    t0 = time.monotonic()
    with pytest.raises(PdmcfgAuthError):
        decrypt_config_bundle(dos_bundle, "SomePassword123")
    assert (time.monotonic() - t0) < 0.05

    # P2.2-E: NFD Vietnamese password on export == NFC password on import
    nfd_pw = unicodedata.normalize("NFD", "Mật khẩu dự án 2026")
    nfc_pw = unicodedata.normalize("NFC", "Mật khẩu dự án 2026")
    assert nfd_pw != nfc_pw

    cfg_a = AppConfig.create(base_dir=tmp_path / "pc_a", portable=True)
    cfg_a.ai.api_keys = ["AIzaSy_PortableSecretKey_12345"]
    cfg_a.ai.route_non_admin_text_to_vision = True
    cfg_a.ai.set_provider_entries(
        [
            AiProviderEntry(
                id="ollama",
                name="Ollama Local",
                base_url="http://localhost:11434/v1",
                model="qwen2.5vl",
                api_keys=[],
                requires_api_key=False,
            )
        ]
    )
    svc_a = SettingsService(initialized_db, cfg_a)
    bundle_file = tmp_path / "usb_transfer.pdmcfg"
    svc_a.export_encrypted_config(bundle_file, nfd_pw, iterations=200_000)

    cfg_b = AppConfig.create(base_dir=tmp_path / "pc_b", portable=True)
    svc_b = SettingsService(initialized_db, cfg_b)
    stats = svc_b.import_encrypted_config(bundle_file, nfc_pw, overwrite=False)
    assert stats["added_keys"] == 1
    assert cfg_b.ai.api_keys == ["AIzaSy_PortableSecretKey_12345"]
    assert cfg_b.ai.route_non_admin_text_to_vision is True
    assert any(p["base_url"] == "http://localhost:11434/v1" for p in cfg_b.ai.providers)

    # P2.2-F: SSRF / file:// provider base_url rejected during decrypt/import
    with pytest.raises(PdmcfgAuthError):
        encrypt_config_bundle(
            {
                "ai": {
                    "providers": [
                        {"id": "evil", "base_url": "file:///C:/Windows/win.ini", "api_keys": []}
                    ]
                }
            },
            nfc_pw,
            iterations=200_000,
        )
    with pytest.raises(PdmcfgAuthError):
        encrypt_config_bundle(
            {
                "ai": {
                    "providers": [
                        {"id": "ssrf", "base_url": "http://169.254.169.254/latest", "api_keys": []}
                    ]
                }
            },
            nfc_pw,
            iterations=200_000,
        )
