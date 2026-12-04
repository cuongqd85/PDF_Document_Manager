"""PySide6 / pytest-qt integration tests for Phase 5 Excel Export UI and worker."""

from __future__ import annotations

from pathlib import Path

import openpyxl

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.export_excel_dialog import ExcelExportDialog
from tests.fixtures.pdf_factory import create_text_pdf


def test_catalog_export_button_dialog_pagination_bypass_and_filter_preserved(
    qtbot,
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    pdf_dir = tmp_path / "Docs"
    pdf_dir.mkdir()
    for i in range(1, 6):
        create_text_pdf(
            pdf_dir / f"qd_{i}.pdf",
            [
                [
                    "UY BAN NHAN DAN THANH PHO HA NOI",
                    f"So: {100 + i}/QD-UBND",
                    "Ha Noi, ngay 15 thang 05 nam 2026",
                    "QUYET DINH",
                    f"Ve viec phe duyet hang muc so {i}",
                    "Kinh gui: Ban Quan ly du an Duong sat.",
                ]
            ],
        )
    for j in range(1, 3):
        create_text_pdf(
            pdf_dir / f"cv_{j}.pdf",
            [
                [
                    "BO TAI CHINH",
                    f"So: {200 + j}/CV-BTC",
                    "Ha Noi, ngay 16 thang 05 nam 2026",
                    f"V/v tra loi thac mac so {j}",
                ]
            ],
        )

    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc_repo = DocumentRepository(initialized_db)
    ext = ExtractionService(initialized_db)
    for d in doc_repo.list_by_folder(1):
        if d.id is not None:
            ext.extract_document(d.id)

    win = MainWindow(initialized_db, tmp_config)
    qtbot.addWidget(win)
    win.show()
    win.navigate_to(MainWindow.IDX_DOCUMENTS)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    # Set tiny UI page size = 2 & filter to Quyết định (5 matching out of 7 total)
    assert win.documents_view.btn_export_excel.isVisible()
    win.documents_view._page_size = 2
    idx_qd = win.documents_view.cmb_doc_type.findData("Quyết định")
    assert idx_qd >= 0
    win.documents_view.cmb_doc_type.setCurrentIndex(idx_qd)
    win.documents_view._on_apply_filters()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.documents_view.model.rowCount() == 2  # Only 2 rows shown on page 1

    dlg = ExcelExportDialog(
        win.excel_export_service,
        win.settings_service,
        win.documents_view.current_filter(),
        parent=win,
    )
    qtbot.addWidget(dlg)

    assert dlg.filtered_count == 5
    assert dlg.total_count == 7
    assert dlg.rad_filtered.isChecked()

    out_dir = tmp_path / "Exports"
    out_dir.mkdir()
    dlg.txt_dir.setText(str(out_dir))
    dlg.txt_filename.setText("ket_qua_loc.xlsx")

    assert dlg.start_export(confirm_overwrite=False) is True
    qtbot.waitUntil(lambda: dlg._last_result is not None, timeout=10000)

    out_file = out_dir / "ket_qua_loc.xlsx"
    assert out_file.exists()
    wb = openpyxl.load_workbook(out_file)
    ws = wb["Danh mục tài liệu"]
    # All 5 filtered rows exported (not limited to UI pagination of 2 rows!)
    assert ws.max_row == 6
    wb.close()

    # Catalog filter must remain untouched after export
    assert win.documents_view.cmb_doc_type.currentData() == "Quyết định"
    assert win.settings_service.get_ui_setting("excel_export_last_dir") == str(out_dir.resolve())

    dlg.close()
    win.close()
