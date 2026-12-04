"""Comprehensive unit tests for Phase 5 offline OpenPyXL Excel Export."""

from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path
from unittest.mock import patch

import openpyxl
import pytest

from pdf_doc_manager.application.document_service import DocumentFilter
from pdf_doc_manager.application.excel_export_service import (
    ExcelExportError,
    ExcelExportRequest,
    ExcelExportService,
)
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.domain.enums import FileSyncState, ReviewStatus
from pdf_doc_manager.domain.interfaces import IExcelExporter
from pdf_doc_manager.domain.models import DocumentRecord, Project, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
    ProjectRepository,
)
from pdf_doc_manager.infrastructure.export import (
    DEFAULT_EXPORT_COLUMNS,
    OpenPyxlExcelExporter,
    build_pdf_hyperlink,
)
from pdf_doc_manager.infrastructure.ocr.pipeline import CancellationToken
from tests.fixtures.pdf_factory import create_text_pdf


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_exporter_satisfies_protocol_and_default_columns() -> None:
    exporter = OpenPyxlExcelExporter()
    assert isinstance(exporter, IExcelExporter)
    assert len(DEFAULT_EXPORT_COLUMNS) == 24
    assert DEFAULT_EXPORT_COLUMNS[0].header == "STT"
    assert DEFAULT_EXPORT_COLUMNS[-1].header == "Link PDF"


def test_export_all_filtered_pagination_bypass_locks_edits_and_formatting(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    pdf_ready = create_text_pdf(
        pdf_dir / "125_QD_UBND.pdf",
        [
            [
                "UY BAN NHAN DAN THANH PHO HA NOI",
                "So: 125/QD-UBND",
                "Ha Noi, ngay 15 thang 05 nam 2026",
                "QUYET DINH",
                "Ve viec phe duyet ho so thiet ke tuyen metro 2 voi noi dung trich yeu rat dai",
                "Kinh gui: Bo Giao thong van tai; Ban Quan ly du an Duong sat; So Tai chinh.",
                "CHU TICH",
                "Nguyen Van An",
            ]
        ],
    )
    orig_hash = _sha256(pdf_ready)
    orig_mtime = pdf_ready.stat().st_mtime_ns

    proj_id = ProjectRepository(initialized_db).upsert_project(
        Project(code="M2", name="Tuyến Metro số 2")
    )
    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc_repo = DocumentRepository(initialized_db)
    doc = doc_repo.get_by_path(str(pdf_ready.resolve()))
    assert doc is not None and doc.id is not None
    ExtractionService(initialized_db).extract_document(doc.id)

    # Apply manual user edits + locks on doc_number, recipients_to, project, notes
    rev = ReviewService(initialized_db)
    long_kinh_gui = (
        "Bộ Giao thông vận tải;\n"
        "- Ủy ban nhân dân Thành phố Hà Nội;\n"
        "- Ban Quản lý dự án Đường sắt (ghi chú giữ nguyên văn từ DB)."
    )
    rev.edit_field(doc.id, "doc_number", "125/QĐ-UBND-ĐÃ-SỬA", lock=True)
    rev.edit_field(doc.id, "recipients_to", long_kinh_gui, lock=True)
    rev.edit_project(doc.id, proj_id, lock=True)
    rev.mark_verified(doc.id, note="Đã đối chiếu bản giấy")

    # Seed 65 synthetic records + non-ready cloud/syncing/missing records in DB to test >50 pagination bypass & sync hyperlinks
    folder = FolderRepository(initialized_db).ensure_folder(WatchedFolder(path=str(pdf_dir)))
    assert folder.id is not None
    for idx in range(1, 66):
        state = FileSyncState.READY
        if idx == 1:
            state = FileSyncState.ONLINE_ONLY
        elif idx == 2:
            state = FileSyncState.SYNCING
        elif idx == 3:
            state = FileSyncState.LOCKED
        elif idx == 4:
            state = FileSyncState.MISSING
        elif idx == 5:
            state = FileSyncState.ERROR
        doc_repo.upsert_document(
            DocumentRecord(
                folder_id=folder.id,
                file_path=str(pdf_dir / f"extra_{idx:03d}.pdf"),
                folder_path=str(pdf_dir),
                relative_path=f"extra_{idx:03d}.pdf",
                file_name=f"extra_{idx:03d}.pdf",
                file_size=100,
                mtime_ns=100,
                sha256=f"{idx:064d}",
                file_sync_state=state,
                page_count=3,
                doc_number=f"{idx:03d}/CV-BGTVT",
                issue_date="2026-06-01" if idx % 2 == 0 else None,
                doc_type="Công văn",
                summary=None if idx == 6 else f"Công văn số {idx} tiếng Việt có dấu",
                review_status=ReviewStatus.NEEDS_REVIEW,
            )
        )

    export_svc = ExcelExportService(initialized_db)
    out_all = tmp_path / "out" / export_svc.default_filename()
    res_all = export_svc.export(
        ExcelExportRequest(output_path=out_all, export_all=True)
    )
    assert res_all.exported_count == 66
    assert res_all.column_count == 24
    assert out_all.exists()

    # Open with openpyxl and inspect full styling, hyperlinks, values, freeze panes, AutoFilter
    wb = openpyxl.load_workbook(out_all)
    assert wb.sheetnames == ["Danh mục tài liệu"]
    ws = wb["Danh mục tài liệu"]
    assert ws.max_row == 67  # 1 header + 66 rows
    assert ws.max_column == 24
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref == "A1:X67"
    assert ws.cell(1, 1).value == "STT"
    assert ws.cell(1, 1).font.bold is True
    assert ws.cell(1, 7).value == "Trích yếu nội dung"
    assert ws.cell(1, 8).value == "Kính gửi"
    assert ws.cell(1, 24).value == "Link PDF"

    # Find row for real READY pdf_ready ("125/QĐ-UBND-ĐÃ-SỬA")
    ready_row = None
    online_row = None
    syncing_row = None
    for r in range(2, ws.max_row + 1):
        assert ws.cell(r, 1).value == r - 1  # Sequential STT
        assert ws.row_dimensions[r].height is None  # No fixed height clipping long text
        if ws.cell(r, 2).value == "125/QĐ-UBND-ĐÃ-SỬA":
            ready_row = r
        if ws.cell(r, 2).value == "001/CV-BGTVT":
            online_row = r
        if ws.cell(r, 2).value == "002/CV-BGTVT":
            syncing_row = r

    assert ready_row is not None
    assert isinstance(ws.cell(ready_row, 3).value, date) or str(ws.cell(ready_row, 3).value).startswith("2026-05-15")
    assert ws.cell(ready_row, 3).number_format == "dd/mm/yyyy"
    assert ws.cell(ready_row, 8).value == long_kinh_gui
    assert ws.cell(ready_row, 8).alignment.wrap_text is True
    assert ws.cell(ready_row, 9).value == "Tuyến Metro số 2"
    assert ws.cell(ready_row, 23).value == "Đã đối chiếu bản giấy"
    assert ws.cell(ready_row, 24).value == "Mở PDF"
    assert ws.cell(ready_row, 24).hyperlink is not None
    link_target = str(ws.cell(ready_row, 24).hyperlink.target)
    assert not link_target.startswith("file:///")
    assert "%" not in link_target
    assert link_target.endswith("125_QD_UBND.pdf")

    # ONLINE_ONLY and SYNCING must NEVER have broken hyperlinks or trigger cloud downloads
    assert online_row is not None
    assert ws.cell(online_row, 24).value == "Chỉ trên Cloud (ONLINE_ONLY)"
    assert ws.cell(online_row, 24).hyperlink is None
    assert syncing_row is not None
    assert ws.cell(syncing_row, 24).value == "Đang đồng bộ (SYNCING)"
    assert ws.cell(syncing_row, 24).hyperlink is None
    wb.close()

    # Filtered + custom ordered subset export
    out_flt = tmp_path / "out" / "filtered_custom.xlsx"
    res_flt = export_svc.export(
        ExcelExportRequest(
            output_path=out_flt,
            export_all=False,
            doc_filter=DocumentFilter(doc_type="Quyết định"),
            selected_columns=["doc_number", "summary", "pdf_link"],
        )
    )
    assert res_flt.exported_count == 1
    assert res_flt.column_count == 3
    wb2 = openpyxl.load_workbook(out_flt)
    ws2 = wb2["Danh mục tài liệu"]
    assert [ws2.cell(1, c).value for c in range(1, 4)] == [
        "Số văn bản",
        "Trích yếu nội dung",
        "Link PDF",
    ]
    assert ws2.cell(2, 1).value == "125/QĐ-UBND-ĐÃ-SỬA"
    wb2.close()

    # Verify PDF source, DB integrity, locks & user edits remain 100% preserved
    assert _sha256(pdf_ready) == orig_hash
    assert pdf_ready.stat().st_mtime_ns == orig_mtime
    assert initialized_db.check_integrity() == (True, ["ok"])
    reloaded = doc_repo.get_by_id(doc.id)
    assert reloaded is not None
    assert reloaded.doc_number == "125/QĐ-UBND-ĐÃ-SỬA"
    assert "doc_number" in reloaded.locked_fields


def test_export_error_handling_empty_invalid_locked_and_cancel(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    svc = ExcelExportService(initialized_db)

    # Empty DB raises Vietnamese ExcelExportError
    with pytest.raises(ExcelExportError, match="Không có dữ liệu"):
        svc.export(ExcelExportRequest(output_path=tmp_path / "empty.xlsx", export_all=True))

    # Invalid Windows filename characters
    with pytest.raises(ExcelExportError, match="không hợp lệ"):
        svc.validate_output_path(tmp_path / "bad:name*.xlsx")

    # Relative hyperlink helper falls back safely across missing/cloud states
    cloud_doc = DocumentRecord(
        folder_id=1,
        file_path="G:/My Drive/test.pdf",
        folder_path="G:/My Drive",
        relative_path="test.pdf",
        file_name="test.pdf",
        file_size=10,
        mtime_ns=1,
        sha256="a" * 64,
        file_sync_state=FileSyncState.ONLINE_ONLY,
    )
    target, text = build_pdf_hyperlink(cloud_doc, output_path=tmp_path / "out.xlsx")
    assert target is None and "ONLINE_ONLY" in text

    # PermissionError simulating open/locked Excel file & CancellationToken
    folder = FolderRepository(initialized_db).ensure_folder(WatchedFolder(path=str(tmp_path)))
    assert folder.id is not None
    DocumentRepository(initialized_db).upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            file_path=str(tmp_path / "a.pdf"),
            folder_path=str(tmp_path),
            relative_path="a.pdf",
            file_name="a.pdf",
            file_size=10,
            mtime_ns=1,
            sha256="b" * 64,
        )
    )
    tok = CancellationToken()
    tok.cancel()
    with pytest.raises(ExcelExportError, match="hủy"):
        svc.export(
            ExcelExportRequest(output_path=tmp_path / "cancel.xlsx", export_all=True),
            cancellation_token=tok,
        )

    with patch("openpyxl.workbook.workbook.Workbook.save", side_effect=PermissionError("locked")):
        with pytest.raises(ExcelExportError, match="đang được mở"):
            svc.export(
                ExcelExportRequest(output_path=tmp_path / "locked.xlsx", export_all=True)
            )
