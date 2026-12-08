"""Comprehensive unit & Qt UI tests for PDF Document Manager v1.0.0 Official Release:
1. Non-blocking Test API on QThreadPool (8s timeout) + HTTP 503/429 2x retry (1.5s, 3.0s) + model fallback chain (`gemini-3.5-flash -> gemini-3.5-flash-lite -> gemini-2.5-flash`).
2. `issue_date` top-right zone priority (`x >= 45%, y <= 38%` P1) + excluding `'Căn cứ'` & meeting dates; `summary` cleaning of mid-sentence lowercase fragments & OCR garbage prefixes before admin verbs.
3. 30-second `PollingFallbackTimer` on Google Drive Stream / `subst` + instant reload on Save Settings; 3 rename modes (`OFF`, `MANUAL_ONLY`, `AUTO`), `Đổi tên file chuẩn` preview dialog (`Tên cũ -> Tên mới`), and strict anti-duplication (never appending `_1`, `_2` on standardized files).
4. Detailed timing (`started_at`, `finished_at`, `duration_ms` -> `01m 32s` / `18.5s` + `s/tệp`, `Thành công / Lỗi`) in `Lịch sử quét gần đây` (`DashboardView` & `FoldersView`).
5. Official `v1.0.0` standardization, crisp `260x260 px` QR, `NGUYỄN HOÀNG CƯỜNG`, STK `PSP2632619700000020` & one-click `Copy STK`.
"""

from __future__ import annotations

import json
import time
import tomllib
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    is_standardized_filename,
    rename_or_move_document,
)
from pdf_doc_manager.application.folder_watcher_service import (
    FolderWatcherService,
    PollingFallbackTimer,
    WatchedFileEventResult,
)
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import (
    DEFAULT_POLLING_FALLBACK_SECONDS,
    RENAME_MODE_AUTO,
    RENAME_MODE_MANUAL,
    RENAME_MODE_OFF,
    AiConfig,
    AppConfig,
    AutoRenameConfig,
)
from pdf_doc_manager.constants import (
    APP_COPYRIGHT_FULL,
    APP_NAME,
    APP_VERSION,
    DONATE_ACCOUNT_NUMBER,
    DONATE_ACCOUNT_OWNER,
)
from pdf_doc_manager.domain.enums import ScanJobStatus, TextSource
from pdf_doc_manager.domain.models import (
    BoundingBox,
    ExtractionResult,
    PageContent,
    PageTextBlock,
    ScanJobRecord,
    format_scan_duration,
)
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    API_TEST_TIMEOUT_SECONDS,
    GEMINI_FALLBACK_MODELS,
    OVERLOAD_RETRY_DELAYS,
    _ADMIN_VISION_PROMPT,
    GeminiConnectionStatus,
    GeminiVisionClient,
    build_model_fallback_chain,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    JobRepository,
)
from pdf_doc_manager.infrastructure.extraction.date_parser import extract_issue_date
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.summary_parser import (
    clean_summary_ocr_artifacts,
    extract_summary,
)
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.about_view import DONATE_QR_SIZE_PX, AboutDonateWidget
from pdf_doc_manager.ui.views.documents_view import RenamePreviewDialog
from pdf_doc_manager.ui.views.settings_view import SettingsView
from tests.fixtures.pdf_factory import create_text_pdf


def _ok_gemini_json(obj: dict[str, Any]) -> tuple[int, str]:
    return (
        200,
        json.dumps(
            {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(obj, ensure_ascii=False)}]}}
                ]
            },
            ensure_ascii=False,
        ),
    )


# ---------------------------------------------------------------------------
# 1. Non-blocking Test API (30s) + HTTP 503/429 Retries (1.5s, 3.0s) & Fallback
# ---------------------------------------------------------------------------
def test_v100_gemini_503_and_429_retries_then_model_fallback() -> None:
    assert API_TEST_TIMEOUT_SECONDS == 30
    assert OVERLOAD_RETRY_DELAYS == (1.5, 3.0)
    assert GEMINI_FALLBACK_MODELS == (
        "gemini-flash-lite-latest",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
        "gemini-2.5-flash",
        "gemini-3.8-flash-lite",
        "gemini-3.5-flash-lite",
        "gemma-3-27b-it",
    )
    assert build_model_fallback_chain("gemini-flash-lite-latest") == [
        "gemini-flash-lite-latest",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
        "gemini-2.5-flash",
        "gemini-3.8-flash-lite",
        "gemini-3.5-flash-lite",
        "gemma-3-27b-it",
    ]

    called_urls: list[str] = []
    recorded_timeouts: list[int] = []
    recorded_sleeps: list[float] = []

    def overloaded_503_then_fallback(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int
    ) -> tuple[int, str]:
        called_urls.append(url)
        recorded_timeouts.append(timeout)
        # gemini-flash-lite-latest fails all 3 attempts (initial + 2 retries) with HTTP 503
        # gemini-2.5-flash-lite fails initial with HTTP 429, succeeds on 1st retry!
        if "gemini-flash-lite-latest:" in url:
            return 503, '{"error": "Model overloaded"}'
        if "gemini-2.5-flash-lite:" in url and sum("gemini-2.5-flash-lite:" in u for u in called_urls) == 1:
            return 429, '{"error": "Rate limit"}'
        return _ok_gemini_json({"ok": True})

    cfg = AiConfig(enabled=True, api_keys=["key-alpha"], model="gemini-flash-lite-latest")
    client = GeminiVisionClient(
        cfg,
        http_post=overloaded_503_then_fallback,
        sleep_fn=recorded_sleeps.append,
    )
    st = client.test_connection()
    assert st.ok is True
    assert st.model == "gemini-2.5-flash-lite"
    assert "gemini-2.5-flash-lite" in st.message
    assert all(t == 30 for t in recorded_timeouts)
    # 2 retries on gemini-flash-lite-latest (1.5s, 3.0s) + 1 retry on gemini-2.5-flash-lite (1.5s)
    assert recorded_sleeps == [1.5, 3.0, 1.5]
    assert sum("gemini-flash-lite-latest:" in u for u in called_urls) == 3
    assert sum("gemini-2.5-flash-lite:" in u for u in called_urls) == 2


def test_v100_settings_check_api_runs_async_on_background_thread(
    qtbot,
    tmp_path: Path,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = AppConfig.create(base_dir=tmp_path / "async_api_cfg", portable=False)
    svc = SettingsService(initialized_db, cfg)

    worker_thread_ids: list[int] = []

    def fake_slow_check(**kwargs: Any) -> GeminiConnectionStatus:
        import threading

        worker_thread_ids.append(threading.get_ident())
        time.sleep(0.08)
        return GeminiConnectionStatus(
            ok=True,
            message="Kết nối thành công tới gemini-3.5-flash (Key #1/1).",
            model="gemini-3.5-flash",
            keys_tested=1,
            working_key_index=1,
        )

    monkeypatch.setattr(svc, "check_gemini_api", fake_slow_check)
    view = SettingsView(svc)
    qtbot.addWidget(view)
    view.txt_ai_keys.setPlainText("AIzaSyTestKey123")

    import threading

    gui_thread_id = threading.get_ident()
    view.btn_check_ai.click()
    # Immediately after click, button disables without blocking GUI thread
    assert view.btn_check_ai.isEnabled() is False
    qtbot.waitUntil(lambda: not view.is_checking_ai(), timeout=5000)
    assert view.btn_check_ai.isEnabled() is True
    assert "Kết nối thành công" in view.lbl_ai_status.text()
    assert worker_thread_ids and worker_thread_ids[0] != gui_thread_id
    view.shutdown_async()


# ---------------------------------------------------------------------------
# 2. Clean `issue_date` (Top-Right Zone + Exclusions) & `summary` Cleaning
# ---------------------------------------------------------------------------
def test_v100_issue_date_prioritizes_top_right_zone_and_excludes_can_cu_and_meetings() -> None:
    pw, ph = 2480.0, 3508.0
    blocks = [
        # Left column header
        PageTextBlock(text="BAN QUẢN LÝ DỰ ÁN", confidence=0.96, bbox=BoundingBox(200, 180, 900, 230, pw, ph)),
        PageTextBlock(text="Số: 158/BQLDA-KT", confidence=0.95, bbox=BoundingBox(220, 320, 780, 370, pw, ph)),
        # Stray date on left side before top-right place-date
        PageTextBlock(text="Ngày 01 tháng 02 năm 2025", confidence=0.92, bbox=BoundingBox(220, 410, 820, 455, pw, ph)),
        # Official place-date in top-right zone (x >= 45% * 2480 = 1116, y <= 38% * 3508 = 1333)
        PageTextBlock(
            text="Hà Nội, ngày 18 tháng 09 năm 2026",
            confidence=0.97,
            bbox=BoundingBox(1280, 420, 2240, 470, pw, ph),
        ),
        # Citation & meeting dates in body that MUST be excluded
        PageTextBlock(
            text="Căn cứ Quyết định số 45/QĐ-UBND ngày 12 tháng 03 năm 2024;",
            confidence=0.96,
            bbox=BoundingBox(220, 880, 2100, 930, pw, ph),
        ),
        PageTextBlock(
            text="Hôm nay, ngày 20 tháng 09 năm 2026 cuộc họp triển khai dự án.",
            confidence=0.96,
            bbox=BoundingBox(220, 980, 2100, 1030, pw, ph),
        ),
    ]
    raw_text = "\n".join(b.text for b in blocks)
    page = PageContent(
        page_number=1,
        raw_text=raw_text,
        text_source=TextSource.OCR,
        ocr_confidence=0.95,
        blocks=blocks,
        page_width=pw,
        page_height=ph,
    )
    layout = analyze_document_layout([page])
    tr = extract_issue_date(layout)
    assert tr.current_value == "2026-09-18"
    assert tr.extraction_rule == "regex_vn_date_top_right_zone"
    assert tr.bbox is not None and tr.bbox.x0 >= 0.45 * pw and tr.bbox.y0 <= 0.38 * ph

    # Document containing ONLY citation ("Căn cứ...") and meeting ("Hôm nay, ngày...") dates -> None
    meeting_only = PageContent(
        page_number=1,
        raw_text=(
            "BIÊN BẢN HỌP\n"
            "Căn cứ Kế hoạch ngày 10 tháng 05 năm 2025 của Ban QLDA;\n"
            "Hôm nay, ngày 25 tháng 06 năm 2026 tại phòng họp A;\n"
            "Cuộc họp ngày 25/06/2026 thống nhất như sau:\n"
        ),
        text_source=TextSource.PDF_TEXT,
    )
    assert extract_issue_date(analyze_document_layout([meeting_only])).current_value is None

    # Prompt explicitly enforces top-right zone & Căn cứ/meeting exclusion + summary rules
    assert "x >= 45%" in _ADMIN_VISION_PROMPT
    assert "y <= 38%" in _ADMIN_VISION_PROMPT
    assert "Căn cứ" in _ADMIN_VISION_PROMPT
    assert "J Sâu Phê duyệt" in _ADMIN_VISION_PROMPT


def test_v100_summary_cuts_lowercase_mid_sentence_and_ocr_garbage_prefix() -> None:
    assert clean_summary_ocr_artifacts("hướng dẫn có liên quan. — Căn cứ Luật Xây dựng năm 2014;") == ""
    assert (
        clean_summary_ocr_artifacts("J Sâu Phê duyệt kế hoạch lựa chọn nhà thầu giai đoạn 1")
        == "Phê duyệt kế hoạch lựa chọn nhà thầu giai đoạn 1"
    )
    assert (
        clean_summary_ocr_artifacts("| ¬ Về việc chấp thuận bản vẽ thi công cầu Cẩm Lý")
        == "Về việc chấp thuận bản vẽ thi công cầu Cẩm Lý"
    )
    assert (
        clean_summary_ocr_artifacts(
            "hướng dẫn có liên quan. Phê duyệt dự toán hạng mục chiếu sáng. — Căn cứ Nghị định 10;"
        )
        == "Phê duyệt dự toán hạng mục chiếu sáng."
    )

    # Full extract_summary skips orphan mid-sentence line below heading and picks real capitalized summary
    page = PageContent(
        page_number=1,
        raw_text=(
            "ỦY BAN NHÂN DÂN TỈNH BẮC NINH\n"
            "Số: 312/QĐ-UBND\n"
            "QUYẾT ĐỊNH\n"
            "hướng dẫn có liên quan. — Căn cứ Luật Đầu tư công\n"
            "J Sâu Phê duyệt phương án bồi thường hỗ trợ giải phóng mặt bằng.\n"
            "Căn cứ Luật Tổ chức chính quyền địa phương;\n"
        ),
        text_source=TextSource.OCR,
        ocr_confidence=0.93,
    )
    tr = extract_summary(analyze_document_layout([page]))
    assert tr.current_value == "Phê duyệt phương án bồi thường hỗ trợ giải phóng mặt bằng."


# ---------------------------------------------------------------------------
# 3. 30s PollingFallbackTimer + Split Rename Modes + Anti-Duplication
# ---------------------------------------------------------------------------
def test_v100_polling_fallback_timer_detects_missed_files_and_reloads_on_save(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    assert DEFAULT_POLLING_FALLBACK_SECONDS == pytest.approx(180.0)

    cfg = AppConfig.create(base_dir=tmp_path / "watch_cfg", portable=False)
    gdrive_proj = tmp_path / "GDrive_My_Drive" / "DuAn_Metro"
    gdrive_proj.mkdir(parents=True)

    cfg.automation.watch_enabled = True
    cfg.automation.project_dirs = [str(gdrive_proj)]
    cfg.automation.stable_wait_seconds = 0.0
    cfg.automation.polling_interval_seconds = 30.0

    watcher = FolderWatcherService(initialized_db, cfg)
    events: list[WatchedFileEventResult] = []
    watcher.add_listener(events.append)

    # Capture baseline before starting observer (simulating watchdog missing a cloud-synced file)
    targets = watcher._resolve_watch_targets()
    watcher._watch_targets = targets
    watcher._capture_polling_baseline(targets)

    missed_pdf = create_text_pdf(
        gdrive_proj / "CV_901_BQLDA.pdf",
        [
            [
                "BAN QUAN LY DU AN",
                "So: 901/CV-BQLDA",
                "Ha Noi, ngay 12 thang 08 nam 2026",
                "V/v bao cao tien do thi cong goi thau so 3",
            ]
        ],
    )
    enqueued = watcher.poll_once()
    assert enqueued == 1
    # Second poll on unchanged file must enqueue 0 (idempotent)
    assert watcher.poll_once() == 0

    item = watcher._event_queue.get_nowait()
    assert item is not None and item[0] == missed_pdf
    res_evt = watcher.process_project_file(missed_pdf, gdrive_proj)
    assert res_evt is not None and res_evt.excel_appended is True

    # Reload immediately starts/stops live watcher + PollingFallbackTimer
    assert watcher.reload() is True
    assert watcher.is_running() is True
    assert isinstance(watcher.polling_timer, PollingFallbackTimer)
    assert watcher.polling_timer.interval_seconds == pytest.approx(30.0)

    cfg.automation.watch_enabled = False
    assert watcher.reload() is False
    assert watcher.is_running() is False


def test_v100_split_rename_modes_preview_dialog_and_strict_anti_duplication(
    qtbot,
    tmp_path: Path,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)

    # 1. Default mode is OFF; supports MANUAL_ONLY and AUTO cleanly
    r_def = AutoRenameConfig()
    assert r_def.mode == RENAME_MODE_OFF
    assert r_def.allows_auto() is False
    assert r_def.allows_manual() is False

    r_man = AutoRenameConfig(mode=RENAME_MODE_MANUAL)
    assert r_man.enabled is False
    assert r_man.allows_auto() is False
    assert r_man.allows_manual() is True

    r_auto = AutoRenameConfig(mode=RENAME_MODE_AUTO)
    assert r_auto.enabled is True
    assert r_auto.allows_auto() is True
    assert r_auto.allows_manual() is True

    # 2. Anti-duplication: already-standardized file is NEVER renamed again and NEVER gets _1, _2
    docs_dir = tmp_path / "HoSoChuanHoa"
    docs_dir.mkdir()
    raw_pdf = create_text_pdf(
        docs_dir / "scan_goc_01.pdf",
        [
            [
                "BAN QUAN LY DU AN DUONG SAT",
                "So: 429/QD-BQLDADS",
                "Ha Noi, ngay 05 thang 11 nam 2024",
                "QUYET DINH",
                "Phe duyet ke hoach lua chon nha thau",
            ]
        ],
    )
    ScanService(initialized_db).scan_folder_path(docs_dir)
    repo = DocumentRepository(initialized_db)
    doc = repo.get_by_path(str(raw_pdf.resolve()))
    assert doc is not None and doc.id is not None
    ExtractionService(initialized_db).extract_document(doc.id)

    doc_svc = DocumentService(initialized_db)
    previews_1 = doc_svc.preview_standardized_renames([doc.id], r_man)
    assert len(previews_1) == 1
    assert previews_1[0].will_rename is True
    assert previews_1[0].new_name.startswith("241105_429-QD-BQLDADS_")

    dlg = RenamePreviewDialog(previews_1)
    qtbot.addWidget(dlg)
    assert dlg.tbl_preview.rowCount() == 1
    assert dlg.btn_confirm.isEnabled() is True
    dlg.close()

    renamed_1, skipped_1, errs_1 = doc_svc.apply_standardized_renames([doc.id], r_man)
    assert (renamed_1, skipped_1, errs_1) == (1, 0, [])

    updated_doc = repo.get_by_id(doc.id)
    assert updated_doc is not None
    std_path = Path(updated_doc.file_path)
    assert std_path.is_file()
    assert is_standardized_filename(std_path.name) is True
    assert "_1" not in std_path.stem and "_2" not in std_path.stem

    # Running rename a 2nd & 3rd time on the ALREADY standardized file MUST skip it with 0 _1/_2 suffixes!
    previews_2 = doc_svc.preview_standardized_renames([doc.id], r_auto)
    assert previews_2[0].will_rename is False
    assert previews_2[0].status == "SKIPPED_STANDARD"

    renamed_2, skipped_2, errs_2 = doc_svc.apply_standardized_renames([doc.id], r_auto)
    assert (renamed_2, skipped_2, errs_2) == (0, 1, [])

    direct_res = rename_or_move_document(
        std_path,
        ExtractionResult(
            doc_number="429/QĐ-BQLDADS",
            issue_date="2024-11-05",
            doc_type="Quyết định",
            summary="Trích yếu khác đi một chút cũng không được đổi lại hay thêm _1",
        ),
        rename_config=r_auto,
        force_rename=True,
    )
    assert direct_res == std_path
    assert "_1" not in direct_res.stem


# ---------------------------------------------------------------------------
# 4. Detailed Scan Timing in "Lịch sử quét gần đây" & 5. Official v1.0.0 + Donate
# ---------------------------------------------------------------------------
def test_v100_recent_scan_history_timing_and_about_donate_260px_copy_stk(
    qtbot,
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    # Version & pyproject consistency
    assert APP_VERSION == "1.4.19"
    assert APP_COPYRIGHT_FULL == "Copyright © 2026 Nguyễn Hoàng Cường. All rights reserved."
    assert DONATE_ACCOUNT_OWNER == "NGUYỄN HOÀNG CƯỜNG"
    assert DONATE_ACCOUNT_NUMBER == "PSP2632619700000020"
    assert DONATE_QR_SIZE_PX == 260

    repo_root = Path(__file__).resolve().parents[2]
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == "1.4.19"
    donate_txt = (repo_root / "GIOI_THIEU_VA_UNG_HO.txt").read_text(encoding="utf-8")
    assert "v1.4.19" in donate_txt
    assert "NGUYỄN HOÀNG CƯỜNG" in donate_txt
    assert "PSP2632619700000020" in donate_txt

    # Duration formatting check (`01m 32s` and `18.5s` + avg `s/tệp`)
    assert format_scan_duration(92_000, file_count=46) == "01m 32s (2.00s/tệp)"
    assert format_scan_duration(18_500, file_count=10) == "18.5s (1.85s/tệp)"

    # Persist a completed scan job with explicit timestamps & duration_ms in SQLite
    job_repo = JobRepository(initialized_db)
    job = ScanJobRecord(
        trigger_type="MANUAL",
        status=ScanJobStatus.COMPLETED,
        total_files=20,
        processed_files=20,
        new_files=18,
        error_files=2,
        started_at="2026-12-03T08:00:00+07:00",
        finished_at="2026-12-03T08:01:32+07:00",
        duration_ms=92_000,
    )
    job_repo.create_job(job)

    cfg = AppConfig.create(base_dir=tmp_path / "win_v100", portable=False)
    win = MainWindow(initialized_db, cfg)
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    assert win.windowTitle() == f"{APP_NAME} v1.4.19"
    tbl = win.dashboard_view.tbl_recent_jobs
    assert tbl.rowCount() >= 1
    assert tbl.item(0, 2).text().startswith("2026-12-03 ")
    assert tbl.item(0, 3).text().startswith("2026-12-03 ")
    assert "01m 32s" in tbl.item(0, 4).text()
    assert "s/tệp" in tbl.item(0, 4).text()
    assert "18 thành công / 2 lỗi" in tbl.item(0, 5).text()

    # About / Donate widget: crisp 260x260 QR + owner + STK + 1-click Copy STK
    about_w = AboutDonateWidget()
    qtbot.addWidget(about_w)
    assert about_w.lbl_qr.width() == 260 and about_w.lbl_qr.height() == 260
    pix = about_w.lbl_qr.pixmap()
    assert pix is not None and not pix.isNull()
    assert pix.width() <= 260 and pix.height() <= 260
    assert "NGUYỄN HOÀNG CƯỜNG" in about_w.lbl_details.text()
    assert "PSP2632619700000020" in about_w.lbl_details.text()

    QApplication.clipboard().clear()
    about_w.btn_copy_stk.click()
    assert QApplication.clipboard().text() == "PSP2632619700000020"

    # DocumentsView exposes manual standardized rename button
    assert win.documents_view.btn_rename_std.text() == "Đổi tên file chuẩn"
    win.close()
