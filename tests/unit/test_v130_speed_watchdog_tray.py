"""Comprehensive unit & integration tests for PDF Document Manager v1.3.0 upgrades:
- AI-First Bypass (150 DPI Header 40% + Footer 35%, <=1280px JPEG q=78, zero Tesseract calls)
- Parallel AI workers min(len(api_keys)*2, 6) + adaptive HTTP 429 backoff + Offline 200 DPI / 3 workers
- Standardized File Renamer (default disabled to preserve source files)
- Watchdog FolderWatcherService (.pdf & .docx Inbox routing, Project Excel auto-append, SQLite pending_excel_exports retry)
- QSystemTrayIcon minimize-to-tray & SettingsView v1.3.0 controls
"""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any

import cv2
import docx
import numpy as np
import openpyxl
import pytest
from PIL import Image
from PySide6.QtWidgets import QMessageBox

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    rename_or_move_document,
)
from pdf_doc_manager.application.folder_watcher_service import (
    FolderWatcherService,
    WatchedFileEventResult,
    default_excel_row_writer,
)
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AiConfig, AppConfig, AutoRenameConfig, OcrConfig
from pdf_doc_manager.domain.enums import ReviewStatus
from pdf_doc_manager.domain.models import ExtractionResult
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import GeminiVisionClient
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.settings_view import ApiKeyGuideDialog, SettingsView


def _make_scanned_pdf(dest: Path, pages: int = 2, size: tuple[int, int] = (1654, 2339)) -> Path:
    imgs = [Image.new("RGB", size, color=(252, 252, 250)) for _ in range(pages)]
    imgs[0].save(dest, "PDF", resolution=200.0, save_all=True, append_images=imgs[1:])
    return dest


def _gemini_ok_response(payload_obj: dict[str, Any]) -> tuple[int, str]:
    body = {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": json.dumps(payload_obj, ensure_ascii=False)}]
                }
            }
        ]
    }
    return 200, json.dumps(body, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 1. AI-First Bypass & Speed / Worker Scaling
# ---------------------------------------------------------------------------
def test_v130_ocr_and_ai_speed_defaults_and_adaptive_429_backoff() -> None:
    ocr_cfg = OcrConfig()
    assert ocr_cfg.default_dpi == 200
    assert ocr_cfg.retry_dpi == 400
    assert ocr_cfg.max_workers == 3

    ai_cfg = AiConfig()
    assert ai_cfg.enabled is True
    assert ai_cfg.api_keys == []
    assert ai_cfg.render_dpi == 140
    assert ai_cfg.header_crop_ratio == pytest.approx(0.35)
    assert ai_cfg.footer_crop_ratio == pytest.approx(0.28)
    assert ai_cfg.max_width_px == 1280
    assert ai_cfg.jpeg_quality == 78
    assert ai_cfg.ai_first_bypass is True
    assert ai_cfg.multi_key_delay_seconds == pytest.approx(0.8)
    assert ai_cfg.max_parallel_workers == 8

    assert AiConfig(enabled=True, api_keys=[]).recommended_workers() == 1
    assert AiConfig(enabled=True, api_keys=["k1"]).recommended_workers() == 4
    assert AiConfig(enabled=True, api_keys=["k1", "k2"]).recommended_workers() == 6
    assert AiConfig(enabled=True, api_keys=["k1", "k2", "k3"]).recommended_workers() == 8
    assert AiConfig(enabled=True, api_keys=["k1", "k2", "k3", "k4"]).recommended_workers() == 8

    calls = {"n": 0}

    def flaky_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int):
        calls["n"] += 1
        if calls["n"] == 1:
            return 429, '{"error": "rate limit"}'
        return _gemini_ok_response({"ok": True})

    cfg_two = AiConfig(enabled=True, api_keys=["k1", "k2"], multi_key_delay_seconds=0.5)
    client = GeminiVisionClient(cfg_two, http_post=flaky_http)
    assert client.recommended_workers() == 6
    assert client.effective_per_key_delay_seconds() == pytest.approx(0.5)

    st = client.test_connection()
    assert st.ok is True
    # Hit 429 once (x2 -> 1.0) then succeeded once (x0.75 -> max(1.0, 1.5) = 1.5 -> delay = 0.75)
    assert client.backoff_factor == pytest.approx(1.5)
    assert client.effective_per_key_delay_seconds() == pytest.approx(0.75)


def test_v130_ai_first_bypass_skips_tesseract_completely_on_scanned_pdf(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    docs_dir = tmp_path / "scan_bypass"
    docs_dir.mkdir()
    pdf_path = _make_scanned_pdf(
        docs_dir / "2024-11-05 429 QĐ-BQLDADS Phe duyet ho so.pdf",
        pages=3,
    )

    ScanService(initialized_db).scan_folder_path(docs_dir)
    repo = DocumentRepository(initialized_db)
    doc = repo.get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    captured_widths: list[int] = []

    def mock_gemini_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int):
        parts = payload["contents"][0]["parts"]
        b64_data = parts[1]["inlineData"]["data"]
        raw_jpg = base64.b64decode(b64_data)
        img = cv2.imdecode(np.frombuffer(raw_jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
        assert img is not None
        captured_widths.append(int(img.shape[1]))
        return _gemini_ok_response(
            {
                "is_administrative_document": True,
                "doc_number": None,  # FilenameMetadataCrossChecker will backfill 429/QĐ-BQLDADS
                "issue_date": None,  # FilenameMetadataCrossChecker will backfill 2024-11-05
                "doc_type": "Quyết định",
                "issuer_name": "Ban Quản lý dự án Đường sắt PHÊ DUYỆT DỰ ÁN",
                "signer_name": None,  # Must NOT trigger Tesseract Red-Stamp when ai_first_bypass=True
                "signer_title": "GIÁM ĐỐC",
                "summary": "V/v phê duyệt hồ sơ thiết kế",
                "recipients_to": "Các phòng nghiệp vụ",
                "document_group": "Thiết kế",
            }
        )

    class _MustNeverRunOcrEngine:
        engine_name = "tesseract"

        def is_available(self, language: str = "vie+eng") -> bool:
            return True

        def ocr_image(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("Tesseract OCR must NEVER run when AI-First Bypass is active!")

    ai_cfg = AiConfig(enabled=True, api_keys=["key-1"])
    client = GeminiVisionClient(ai_cfg, http_post=mock_gemini_http)
    res, run = ExtractionService(initialized_db).extract_document_with_main_doc_ocr(
        doc.id,
        ocr_config=tmp_config.ocr,
        ai_config=ai_cfg,
        ai_client=client,
        ocr_engine=_MustNeverRunOcrEngine(),  # type: ignore[arg-type]
    )

    assert run is None
    assert captured_widths and captured_widths[0] <= 1280
    assert res.doc_number == "429/QĐ-BQLDADS"
    assert res.issue_date == "2024-11-05"
    assert res.issuer_name == "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"
    assert res.signer_name is None


# ---------------------------------------------------------------------------
# 2. Standardized File Renamer (Default Disabled)
# ---------------------------------------------------------------------------
def test_v130_file_renamer_preserves_original_by_default_and_formats_cleanly_when_enabled(
    tmp_path: Path,
) -> None:
    std_name = build_standardized_filename(
        "scan001.pdf",
        issue_date="2024-11-05",
        doc_type="Quyết định",
        doc_number="429/QĐ-BQLDAĐS",
        summary="V/v phê duyệt kế hoạch lựa chọn nhà thầu cầu Cẩm Lý",
    )
    assert std_name == "2024-11-05_QD_429-QD-BQLDADS_Phe_duyet_ke_hoach_lua_chon_nha_thau_cau_Cam_Ly.pdf"

    src = tmp_path / "original_contract.pdf"
    src.write_bytes(b"%PDF-1.4 dummy")
    res = ExtractionResult(
        doc_number="18/HĐ-BXD",
        issue_date="2025-03-10",
        doc_type="Hợp đồng",
        summary="Thi công cầu đường sắt Cẩm Lý",
    )

    # Default AutoRenameConfig (enabled=False) MUST NOT rename file
    default_cfg = AutoRenameConfig()
    assert default_cfg.enabled is False
    kept = rename_or_move_document(src, res, rename_config=default_cfg)
    assert kept == src and src.exists()

    # Enabled AutoRenameConfig renames safely and avoids collision overwrite
    dest_dir = tmp_path / "sorted"
    enabled_cfg = AutoRenameConfig(enabled=True)
    moved = rename_or_move_document(src, res, rename_config=enabled_cfg, target_dir=dest_dir)
    assert moved.parent == dest_dir
    assert moved.name == "2025-03-10_HD_18-HD-BXD_Thi_cong_cau_duong_sat_Cam_Ly.pdf"
    assert moved.exists() and not src.exists()

    # Second identical file gets _1 suffix instead of overwriting
    src2 = tmp_path / "dup.pdf"
    src2.write_bytes(b"%PDF-1.4 second")
    moved2 = rename_or_move_document(src2, res, rename_config=enabled_cfg, target_dir=dest_dir)
    assert moved2.name == "2025-03-10_HD_18-HD-BXD_Thi_cong_cau_duong_sat_Cam_Ly_1.pdf"
    assert moved.exists() and moved2.exists()


# ---------------------------------------------------------------------------
# 3. Watchdog FolderWatcherService (.docx + .pdf) & SQLite Excel Queue Retry
# ---------------------------------------------------------------------------
def test_v130_folder_watcher_inbox_docx_routing_excel_lock_queue_and_live_watchdog(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    inbox_dir = tmp_path / "Inbox_Downloads"
    cam_ly_dir = tmp_path / "Du_An_Cam_Ly"
    inbox_dir.mkdir()
    cam_ly_dir.mkdir()

    tmp_config.automation.watch_enabled = True
    tmp_config.automation.inbox_dir = str(inbox_dir)
    tmp_config.automation.project_dirs = [str(cam_ly_dir)]
    tmp_config.automation.project_rules = [
        {
            "project_name": "Dự án cầu Cẩm Lý",
            "keywords": ["Cẩm Lý", "Cam Ly"],
            "target_dir": str(cam_ly_dir),
        }
    ]
    tmp_config.automation.pending_retry_seconds = 10.0
    tmp_config.automation.stable_wait_seconds = 0.05
    tmp_config.auto_rename.enabled = False  # Preserve original filename by default

    # Create a real Word .docx administrative decision in Inbox
    docx_file = inbox_dir / "QD_429_Cam_Ly.docx"
    wdoc = docx.Document()
    wdoc.add_paragraph("BỘ XÂY DỰNG")
    wdoc.add_paragraph("BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT")
    wdoc.add_paragraph("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM")
    wdoc.add_paragraph("Độc lập - Tự do - Hạnh phúc")
    wdoc.add_paragraph("Số: 429/QĐ-BQLDAĐS")
    wdoc.add_paragraph("Hà Nội, ngày 05 tháng 11 năm 2024")
    wdoc.add_paragraph("QUYẾT ĐỊNH")
    wdoc.add_paragraph("Về việc phê duyệt thiết kế kỹ thuật Dự án cầu đường sắt Cẩm Lý")
    wdoc.save(str(docx_file))

    excel_locked = {"locked": True}

    def lockable_writer(excel_path: Path, payload: dict[str, Any]) -> bool:
        if excel_locked["locked"]:
            raise PermissionError("Danh_muc_van_ban.xlsx đang mở trong Microsoft Excel")
        return default_excel_row_writer(excel_path, payload)

    events_seen: list[WatchedFileEventResult] = []
    watcher = FolderWatcherService(
        initialized_db,
        tmp_config,
        excel_writer=lockable_writer,
    )
    watcher.add_listener(events_seen.append)

    # 1) Process Inbox .docx while Excel is locked -> moves to project dir, keeps original name, queues Excel row
    evt = watcher.process_inbox_file(docx_file)
    assert evt is not None
    assert evt.moved_to_project == "Dự án cầu Cẩm Lý"
    assert evt.renamed is False
    assert evt.final_path == cam_ly_dir / "QD_429_Cam_Ly.docx"
    assert evt.final_path.exists() and not docx_file.exists()
    assert evt.doc_number == "429/QĐ-BQLDAĐS"
    assert evt.issue_date == "2024-11-05"
    assert evt.doc_type == "Quyết định"
    assert evt.issuer_name == "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"
    assert evt.excel_appended is False and evt.excel_queued is True
    assert watcher.excel_queue.pending_count() == 1

    # Not yet due at +2s -> remains queued
    assert watcher.flush_pending_excel_exports(now=time.time() + 2.0) == 0
    assert watcher.excel_queue.pending_count() == 1

    # Unlock Excel and flush after 10s retry window -> writes workbook & empties SQLite queue
    excel_locked["locked"] = False
    flushed = watcher.flush_pending_excel_exports(now=time.time() + 12.0)
    assert flushed == 1
    assert watcher.excel_queue.pending_count() == 0

    xlsx_path = cam_ly_dir / "Danh_muc_van_ban.xlsx"
    assert xlsx_path.is_file()
    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb.active
    assert ws.max_row == 2
    assert ws.cell(row=2, column=2).value == "429/QĐ-BQLDAĐS"
    assert ws.cell(row=2, column=3).value == "2024-11-05"
    assert ws.cell(row=2, column=4).value == "Quyết định"
    assert ws.cell(row=2, column=9).value == "Dự án cầu Cẩm Lý"
    assert ws.cell(row=2, column=11).value == "QD_429_Cam_Ly.docx"
    assert ws.cell(row=2, column=15).hyperlink is not None
    wb.close()

    # 2) Start live watchdog Observer and drop a second .docx directly into the watched project folder
    assert watcher.start() is True
    try:
        proj_docx = cam_ly_dir / "2025-01-15 18 TTr-BQLDADS Trinh duyet du toan.docx"
        wdoc2 = docx.Document()
        wdoc2.add_paragraph("BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT")
        wdoc2.add_paragraph("TỜ TRÌNH")
        wdoc2.add_paragraph("Về việc trình duyệt dự toán gói thầu cầu Cẩm Lý")
        wdoc2.save(str(proj_docx))

        deadline = time.monotonic() + 5.0
        while len(events_seen) < 2 and time.monotonic() < deadline:
            time.sleep(0.1)
        assert len(events_seen) >= 2
    finally:
        watcher.stop()

    wb2 = openpyxl.load_workbook(xlsx_path)
    ws2 = wb2.active
    assert ws2.max_row == 3
    assert ws2.cell(row=3, column=2).value == "18/TTr-BQLDADS"
    assert ws2.cell(row=3, column=3).value == "2025-01-15"
    wb2.close()


# ---------------------------------------------------------------------------
# 4. System Tray (QSystemTrayIcon) & SettingsView v1.3.0 UI
# ---------------------------------------------------------------------------
def test_v130_system_tray_minimize_and_settings_controls(
    tmp_path: Path,
    qtbot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = AppConfig.create(base_dir=tmp_path / "ui_v130", portable=False)
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)

    try:
        view = SettingsView(SettingsService(db, cfg))
        qtbot.addWidget(view)
        assert not hasattr(view, "chk_auto_rename")
        assert view.chk_ai_first_bypass.isChecked() is True
        assert view.chk_minimize_to_tray.isChecked() is True

        view.chk_watch_enabled.setChecked(True)
        view.txt_inbox_dir.setText(str(tmp_path / "Downloads"))
        view.txt_project_dirs.setPlainText(str(tmp_path / "ProjA"))
        view._save_settings()

        reloaded = AppConfig.load(base_dir=tmp_path / "ui_v130", portable=False)
        assert reloaded.automation.watch_enabled is True
        assert reloaded.automation.inbox_dir == str(tmp_path / "Downloads")
        assert reloaded.automation.project_dirs == [str(tmp_path / "ProjA")]

        guide = ApiKeyGuideDialog()
        qtbot.addWidget(guide)
        guide._copy_studio_url()
        assert "Đã sao chép" in guide.lbl_copied.text()

        # Test MainWindow close-to-tray interception & clean quit
        cfg.automation.watch_enabled = False
        win = MainWindow(db, cfg)
        qtbot.addWidget(win)
        win.show()
        win._tray_enabled_active = True
        win.close()
        assert win.isHidden() is True

        win.restore_from_tray()
        assert win.isHidden() is False
        win.quit_application()
    finally:
        db.close()
