"""Unit & Qt UI tests for PDF Document Manager v1.0.0 audit bugfixes & smart watcher workflow:
1. Raw Windows Unicode `Link PDF` in Excel (`excel_exporter.py`, `hyperlink_builder.py`, `folder_watcher_service.py`):
   - No `file:///`, no `urllib.parse.quote` percent-encoding, `subst` virtual drive resolution.
   - Paths > 255 chars automatically shortened via `GetShortPathNameW` or converted to `=HYPERLINK("...", "Mở PDF")`.
2. `YYMMDD` / `YYYYMMDD` leading date split & middle document number extraction (`filename_cross_checker.py`, `doc_number_parser.py`):
   - `260518-BDS-1704bqlda-da5...` -> `1704/BQLDA-DA5` (`2026-05-18`)
   - `261117-BXD-1900...` -> `1900/BXD` (`2026-11-17`)
   - `20251217-BDS-GM-4476bqlda-vp...` -> `4476/BQLDA-VP` (`2025-12-17`, `Giấy mời`)
3. Smart auto-load (`watcher_batch_completed`) + rename recommendation workflow (`suggest_rename_on_new = True`,
   SystemTrayIcon notification, 1-click banner + `RenamePreviewDialog`, anti-duplication & locked-file skip).
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.folder_watcher_service import (
    FolderWatcherService,
    default_excel_row_writer,
)
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import FileSyncState, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import (
    DocumentRecord,
    ExportOptions,
    ExtractionResult,
    PageContent,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.export import (
    MAX_EXCEL_HYPERLINK_LENGTH,
    OpenPyxlExcelExporter,
    build_pdf_hyperlink,
)
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    compact_doc_number_separators,
    extract_doc_number,
    is_compact_date_digits,
    is_valid_doc_number_structure,
    strip_date_prefix_from_doc_number,
)
from pdf_doc_manager.infrastructure.extraction.filename_cross_checker import (
    apply_filename_cross_check,
    parse_filename_metadata,
)
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import is_file_locked_for_rename
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.documents_view import RenamePreviewDialog
from pdf_doc_manager.ui.views.settings_view import SettingsView
from tests.fixtures.pdf_factory import create_text_pdf


# ---------------------------------------------------------------------------
# 1. Excel Raw Windows Unicode Hyperlink, subst Decoding & >255-Char Handling
# ---------------------------------------------------------------------------
def test_excel_exporter_writes_unicode_windows_path_decodes_subst_and_handles_over_255_chars(
    tmp_path: Path,
) -> None:
    vn_dir = tmp_path / "Dự án Cầu Cẩm Lý" / "Hồ sơ thanh toán đợt 1"
    vn_dir.mkdir(parents=True)
    vn_pdf = create_text_pdf(
        vn_dir / "Hồ sơ thanh toán khối lượng hoàn thành (Đợt 1).pdf",
        [["BAN QUAN LY DU AN", "So: 1704/BQLDA-DA5"]],
    )

    # Create a deeply nested >255-char Vietnamese PDF path (using Win32 \\?\ long path prefix)
    import os
    from pdf_doc_manager.infrastructure.watcher.win_fs_utils import to_windows_long_path

    deep_dir = tmp_path
    for idx in range(1, 7):
        deep_dir = deep_dir / f"Thư_mục_hồ_sơ_thanh_toán_giai_đoạn_{idx:02d}_Cầu_Cẩm_Lý"
    os.makedirs(to_windows_long_path(deep_dir), exist_ok=True)
    long_pdf_name = (
        "Báo_cáo_thẩm_tra_hồ_sơ_quyết_toán_hạng_mục_cầu_đường_sắt_Cẩm_Lý_chi_tiết.pdf"
    )
    long_pdf = deep_dir / long_pdf_name
    with open(to_windows_long_path(long_pdf), "wb") as fh:
        fh.write(vn_pdf.read_bytes())
    assert len(str(long_pdf)) > MAX_EXCEL_HYPERLINK_LENGTH

    # Simulate virtual `subst Z:` drive pointing to `vn_dir`
    def fake_dos_query(drive: str) -> str | None:
        if drive.upper() == "Z:":
            return f"\\??\\{vn_dir}"
        return None

    doc_unicode = DocumentRecord(
        folder_id=1,
        file_path=str(vn_pdf),
        folder_path=str(vn_dir),
        relative_path=vn_pdf.name,
        file_name=vn_pdf.name,
        file_size=100,
        mtime_ns=1,
        sha256="1" * 64,
        file_sync_state=FileSyncState.READY,
        doc_number="1704/BQLDA-DA5",
        review_status=ReviewStatus.AUTO_VERIFIED,
    )
    doc_subst = DocumentRecord(
        folder_id=1,
        file_path=f"Z:\\{vn_pdf.name}",
        folder_path="Z:\\",
        relative_path=vn_pdf.name,
        file_name=vn_pdf.name,
        file_size=100,
        mtime_ns=1,
        sha256="2" * 64,
        file_sync_state=FileSyncState.READY,
        doc_number="1900/BXD",
        review_status=ReviewStatus.AUTO_VERIFIED,
    )
    doc_long = DocumentRecord(
        folder_id=1,
        file_path=str(long_pdf),
        folder_path=str(deep_dir),
        relative_path=long_pdf_name,
        file_name=long_pdf_name,
        file_size=100,
        mtime_ns=1,
        sha256="3" * 64,
        file_sync_state=FileSyncState.READY,
        doc_number="4476/BQLDA-VP",
        review_status=ReviewStatus.AUTO_VERIFIED,
    )

    out_formula = tmp_path / "catalog_formula.xlsx"
    exporter = OpenPyxlExcelExporter()
    # A) When short_path_getter returns None (e.g. DriveFS / 8dot3 disabled) -> `=HYPERLINK("...", "Mở PDF")`
    exporter.export(
        [doc_unicode, doc_subst, doc_long],
        out_formula,
        ExportOptions(
            extra_options={
                "dos_device_query": fake_dos_query,
                "short_path_getter": lambda _p: None,
            }
        ),
        selected_columns=["stt", "doc_number", "pdf_link"],
    )

    wb = openpyxl.load_workbook(out_formula)
    ws = wb["Danh mục tài liệu"]

    # Row 2: Direct Vietnamese Unicode Windows path (no file:///, no % encoding)
    c_uni = ws.cell(2, 3)
    assert c_uni.value == "Mở PDF"
    assert c_uni.hyperlink is not None
    assert c_uni.hyperlink.target == str(vn_pdf)
    assert "file:///" not in c_uni.hyperlink.target
    assert "%" not in c_uni.hyperlink.target
    assert "Hồ sơ thanh toán" in c_uni.hyperlink.target

    # Row 3: `subst Z:` decoded to real Windows Unicode path
    c_subst = ws.cell(3, 3)
    assert c_subst.value == "Mở PDF"
    assert c_subst.hyperlink is not None
    assert c_subst.hyperlink.target == str(vn_pdf)
    assert not c_subst.hyperlink.target.upper().startswith("Z:")

    # Row 4: >255 chars without 8.3 short name -> `=HYPERLINK("...", "Mở PDF")` formula
    c_long = ws.cell(4, 3)
    assert c_long.hyperlink is None
    assert isinstance(c_long.value, str)
    assert c_long.value.startswith('=HYPERLINK("')
    assert c_long.value.endswith('", "Mở PDF")')
    assert long_pdf_name in c_long.value
    assert "file:///" not in c_long.value
    wb.close()

    # B) When `GetShortPathNameW` returns a shortened <=255 path -> uses short path in `cell.hyperlink`
    fake_short = str(tmp_path / "THUMUC~1" / "BAOCAO~1.PDF")
    target_short, disp_short = build_pdf_hyperlink(
        doc_long,
        output_path=out_formula,
        short_path_getter=lambda _p: fake_short,
    )
    assert target_short == fake_short
    assert disp_short == "Mở PDF"

    # C) Watcher auto-append Excel writer also writes raw Unicode path (no file:///)
    watcher_xlsx = tmp_path / "auto_watch.xlsx"
    default_excel_row_writer(
        watcher_xlsx,
        {
            "document_path": str(vn_pdf),
            "doc_number": "1704/BQLDA-DA5",
            "file_name": vn_pdf.name,
            "folder_path": str(vn_dir),
            "page_count": 1,
        },
    )
    wb_w = openpyxl.load_workbook(watcher_xlsx)
    ws_w = wb_w.active
    assert ws_w.cell(2, 15).hyperlink is not None
    assert ws_w.cell(2, 15).hyperlink.target == str(vn_pdf)
    assert "file:///" not in ws_w.cell(2, 15).hyperlink.target
    wb_w.close()


# ---------------------------------------------------------------------------
# 2. Split 6/8-Digit Date Prefix (`YYMMDD` / `YYYYMMDD`) & Middle Doc Number
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("file_name", "expected_date", "expected_doc_number", "expected_doc_type"),
    [
        (
            "260518-BDS-1704bqlda-da5 ve viec ho so thanh toan.pdf",
            "2026-05-18",
            "1704/BQLDA-DA5",
            None,
        ),
        (
            "260518-BDS-1704bqlda-da5-vv-thanh-toan.pdf",
            "2026-05-18",
            "1704/BQLDA-DA5",
            None,
        ),
        (
            "261117-BXD-1900 bao cao ket qua tham dinh.pdf",
            "2026-11-17",
            "1900/BXD",
            None,
        ),
        (
            "261117-BXD-1900-vv-gop-y-thiet-ke.pdf",
            "2026-11-17",
            "1900/BXD",
            None,
        ),
        (
            "20251217-BDS-GM-4476bqlda-vp hop kiem diem tien do.pdf",
            "2025-12-17",
            "4476/BQLDA-VP",
            "Giấy mời",
        ),
        (
            "20260106-BDS-12bqldads-da5-Gui UBND tinh ve tinh hinh mat bang.pdf",
            "2026-01-06",
            "12/BQLDAĐS-DA5",
            None,
        ),
        (
            "20251031-BQLDADS-3674bqlda-da5signed Bao cao tinh.pdf",
            "2025-10-31",
            "3674/BQLDA-DA5",
            None,
        ),
        (
            "261125-BDS-De nghi xa cam ly phoi hop GPMB.pdf",
            "2026-11-25",
            None,
            None,
        ),
    ],
)
def test_yymmdd_and_yyyymmdd_prefix_stripped_and_middle_doc_number_extracted(
    file_name: str,
    expected_date: str,
    expected_doc_number: str | None,
    expected_doc_type: str | None,
) -> None:
    meta = parse_filename_metadata(file_name)
    assert meta.issue_date == expected_date
    assert meta.doc_number == expected_doc_number
    assert meta.doc_type_hint == expected_doc_type

    # Cross-check backfills issue_date + clean doc_number and strips any bogus YYMMDD-glued OCR number
    bogus_seed = "261125/BDS-DE" if expected_doc_number is None else "260518/BDS-1704"
    bogus_initial = ExtractionResult(
        doc_number=bogus_seed,
        doc_number_normalized=bogus_seed,
        review_status=ReviewStatus.REVIEW_REQUIRED,
    )
    fixed, changed = apply_filename_cross_check(bogus_initial, file_name)
    assert fixed.issue_date == expected_date
    assert fixed.doc_number == expected_doc_number
    assert "issue_date" in changed
    if expected_doc_type:
        assert fixed.doc_type == expected_doc_type


def test_doc_number_parser_rejects_and_strips_glued_yymmdd_prefixes() -> None:
    assert is_compact_date_digits("260518") is True
    assert is_compact_date_digits("261117") is True
    assert is_compact_date_digits("20251217") is True
    assert is_compact_date_digits("261345") is False
    assert is_compact_date_digits("1704") is False

    assert is_valid_doc_number_structure("260518/BDS-1704")[0] is False
    assert is_valid_doc_number_structure("261117/BXD")[0] is False
    assert strip_date_prefix_from_doc_number("260518-BDS-1704bqlda-da5") == "1704/BQLDA-DA5"
    assert strip_date_prefix_from_doc_number("261117-BXD-1900") == "1900/BXD"
    assert strip_date_prefix_from_doc_number("20251217-BDS-GM-4476bqlda-vp") == "4476/BQLDA-VP"
    assert compact_doc_number_separators("260518-BDS-1704/BQLDA-DA5") == "1704/BQLDA-DA5"

    # Header OCR line containing a compact date code must NOT be mistaken for a doc number
    page = PageContent(
        page_number=1,
        raw_text="BAN QUẢN LÝ DỰ ÁN\nMã lưu: 260518/BDS-HSTT\nHà Nội, ngày 18 tháng 5 năm 2026\n",
        text_source=TextSource.OCR,
        ocr_confidence=0.90,
    )
    tr = extract_doc_number(analyze_document_layout([page]))
    assert tr.current_value is None


# ---------------------------------------------------------------------------
# 3. `watcher_batch_completed` Auto-Load + Rename Recommendation Workflow
# ---------------------------------------------------------------------------
def test_watcher_suggest_rename_setting_and_auto_load_recommendation_workflow(
    qtbot,
    tmp_path: Path,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)

    # 1. Config default `watcher.suggest_rename_on_new = True` + persistence (rename UI moved to dedicated RenameView in v1.1.0)
    cfg_dir = tmp_path / "cfg_watch_rec"
    cfg = AppConfig.create(base_dir=cfg_dir, portable=False)
    assert cfg.watcher.suggest_rename_on_new is True
    cfg.watcher.suggest_rename_on_new = False
    cfg.save()
    assert AppConfig.load(base_dir=cfg_dir, portable=False).watcher.suggest_rename_on_new is False
    cfg.watcher.suggest_rename_on_new = True
    cfg.save()
    assert cfg.watcher.suggest_rename_on_new is True

    # 2. Configure MainWindow + FolderWatcherService on a Project folder (auto_rename OFF by default)
    proj_dir = tmp_path / "DuAn_CamLy"
    proj_dir.mkdir()
    cfg.automation.watch_enabled = False
    cfg.automation.project_dirs = [str(proj_dir)]
    cfg.automation.stable_wait_seconds = 0.0

    win = MainWindow(initialized_db, cfg)
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    # Track tray notifications & watcher_batch_completed emissions
    tray_messages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        win,
        "notify_tray",
        lambda title, msg, duration_ms=4000: tray_messages.append((title, msg)),
    )
    batch_signals: list[list[int]] = []
    win.watcher_batch_completed.connect(batch_signals.append)

    # Switch to DocumentsView initially showing 0 documents
    win.navigate_to(MainWindow.IDX_DOCUMENTS)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.documents_view.model.rowCount() == 0
    assert win.watcher_recommend_banner.isVisible() is False

    # Drop a non-standardized PDF + an ALREADY-standardized PDF into watched folder
    raw_pdf = create_text_pdf(
        proj_dir / "260518-BDS-1704bqlda-da5 ho so thanh toan.pdf",
        [
            [
                "BAN QUAN LY DU AN DUONG SAT",
                "So: 1704/BQLDA-DA5",
                "Ha Noi, ngay 18 thang 05 nam 2026",
                "V/v de nghi thanh toan khoi luong hoan thanh dot 1",
            ]
        ],
    )
    std_pdf = create_text_pdf(
        proj_dir / "2026-05-18_CV_999-BQLDA_Ho_so_da_chuan_hoa.pdf",
        [
            [
                "BAN QUAN LY DU AN",
                "So: 999/BQLDA",
                "Ha Noi, ngay 18 thang 05 nam 2026",
                "V/v ho so da chuan hoa",
            ]
        ],
    )

    win.folder_watcher._watch_targets = [(proj_dir, "project", True)]
    assert win.folder_watcher.poll_once() == 2
    emitted_ids = win.folder_watcher.drain_pending_events()
    assert len(emitted_ids) == 2

    # Wait for async QThreadPool catalog reload triggered automatically by `watcher_batch_completed`
    qtbot.waitUntil(
        lambda: not win.is_ui_loading() and win.documents_view.model.rowCount() == 2,
        timeout=5000,
    )
    assert len(batch_signals) == 1 and batch_signals[0] == emitted_ids
    assert len(tray_messages) == 1
    assert "2 văn bản mới" in tray_messages[0][1]

    # Only the non-standardized PDF is recommended (anti-duplication skips `std_pdf`!)
    assert win.watcher_recommend_banner.isVisible() is True
    assert win.documents_view.rename_recommend_banner.isVisible() is True
    assert len(win._pending_rename_recommendations) == 1
    rec_item = win._pending_rename_recommendations[0]
    assert rec_item.old_name == raw_pdf.name
    assert rec_item.new_name.startswith("2026-05-18_CV_1704-BQLDA-DA5_")

    # Verify RenamePreviewDialog in recommendation mode (`Tên gốc` -> `Tên đề xuất chuẩn` + `Duyệt đổi tên` / `Bỏ qua`)
    dlg_preview = RenamePreviewDialog([rec_item], is_recommendation=True)
    qtbot.addWidget(dlg_preview)
    assert dlg_preview.windowTitle() == "Kiến nghị đổi tên file chuẩn"
    assert dlg_preview.tbl_preview.horizontalHeaderItem(0).text() == "Tên gốc (Hiện tại)"
    assert dlg_preview.tbl_preview.horizontalHeaderItem(1).text() == "Tên đề xuất chuẩn"
    assert "Duyệt đổi tên" in dlg_preview.btn_confirm.text()
    assert dlg_preview.btn_cancel.text() == "Bỏ qua"
    dlg_preview.close()

    # Clicking 1-click recommendation button and approving (`Accepted`) renames `raw_pdf` and hides banner
    monkeypatch.setattr(RenamePreviewDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    assert win.open_rename_recommendation_dialog() is True
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    assert win.watcher_recommend_banner.isVisible() is False
    assert win.documents_view.rename_recommend_banner.isVisible() is False
    updated_doc = DocumentRepository(initialized_db).get_by_id(rec_item.doc_id)
    assert updated_doc is not None
    assert Path(updated_doc.file_path).is_file()
    assert updated_doc.file_name.startswith("2026-05-18_CV_1704-BQLDA-DA5_")
    assert std_pdf.is_file()  # Standardized file untouched, no _1 suffix

    # 3. Locked file safety: a file held open by another process is safely skipped without error
    locked_pdf = create_text_pdf(
        proj_dir / "file_dang_mo_boi_tien_trinh_khac.pdf",
        [
            [
                "BO XAY DUNG",
                "So: 1900/BXD",
                "Ha Noi, ngay 17 thang 11 nam 2026",
                "V/v gop y ho so thiet ke co so",
            ]
        ],
    )
    ScanService(initialized_db).scan_folder_path(proj_dir)
    locked_doc = DocumentRepository(initialized_db).get_by_path(str(locked_pdf.resolve()))
    assert locked_doc is not None and locked_doc.id is not None
    from pdf_doc_manager.application.extraction_service import ExtractionService

    ExtractionService(initialized_db).extract_document(locked_doc.id)

    doc_svc = DocumentService(initialized_db)
    with open(locked_pdf, "rb") as _open_handle:
        assert is_file_locked_for_rename(locked_pdf) is True
        recs_while_locked = doc_svc.build_rename_recommendations([locked_doc.id])
        assert recs_while_locked == []
        renamed_l, skipped_l, errs_l = doc_svc.apply_standardized_renames([locked_doc.id])
        assert (renamed_l, skipped_l, errs_l) == (0, 1, [])
    assert locked_pdf.is_file()

    win.close()
