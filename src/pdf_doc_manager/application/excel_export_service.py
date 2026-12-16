"""Application service orchestrating filtered or full-catalog Excel export."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from pdf_doc_manager.application.document_service import DocumentFilter
from pdf_doc_manager.domain.models import DocumentRecord, ExportOptions
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    ProjectRepository,
)
from pdf_doc_manager.infrastructure.export.excel_exporter import (
    DEFAULT_EXPORT_COLUMNS,
    ExcelExportError,
    OpenPyxlExcelExporter,
)

_INVALID_WIN_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass(slots=True)
class ExcelExportRequest:
    """Parameters describing one Excel catalog export job."""

    output_path: Path
    export_all: bool = False
    doc_filter: DocumentFilter | None = None
    sort_by: str = "issue_date"
    sort_desc: bool = True
    selected_columns: list[str] = field(
        default_factory=lambda: [c.key for c in DEFAULT_EXPORT_COLUMNS]
    )
    use_relative_links: bool = False
    include_audit_summary_sheet: bool = False


@dataclass(slots=True)
class ExcelExportResult:
    """Summary returned when Excel export completes."""

    output_path: Path
    exported_count: int
    column_count: int


class ExcelExportService:
    """Coordinates querying all matching SQLite documents and exporting via OpenPyxlExcelExporter."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        exporter: OpenPyxlExcelExporter | None = None,
    ) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)
        self.project_repo = ProjectRepository(db)
        self.exporter = exporter or OpenPyxlExcelExporter()

    @staticmethod
    def default_filename(now: datetime | None = None) -> str:
        ts = (now or datetime.now()).strftime("%Y%m%d_%H%M")
        return f"Danh_muc_tai_lieu_{ts}.xlsx"

    @staticmethod
    def validate_output_path(output_path: Path) -> Path:
        raw_str = str(output_path).strip()
        if not raw_str:
            raise ExcelExportError("Vui lòng nhập đường dẫn và tên tệp Excel.")

        name = output_path.name.strip()
        if not name or name in (".", ".."):
            raise ExcelExportError("Tên tệp Excel không hợp lệ.")
        if _INVALID_WIN_FILENAME_CHARS_RE.search(name):
            raise ExcelExportError(
                'Tên tệp chứa ký tự không hợp lệ trên Windows (< > : " / \\ | ? *).'
            )
        if not name.lower().endswith(".xlsx"):
            output_path = output_path.with_name(f"{name}.xlsx")

        try:
            resolved = output_path.expanduser().resolve()
        except OSError as exc:
            raise ExcelExportError(f"Đường dẫn lưu file không hợp lệ: {exc}") from exc

        if len(str(resolved)) > 250:
            raise ExcelExportError(
                "Đường dẫn tệp Excel quá dài (> 250 ký tự). Vui lòng chọn thư mục ngắn hơn."
            )
        return resolved

    def count_matching(
        self,
        doc_filter: DocumentFilter | None = None,
        *,
        export_all: bool = False,
    ) -> int:
        repo_filter = None if (export_all or doc_filter is None) else doc_filter.to_repo_dict()
        _, total = self.doc_repo.query_documents(repo_filter, page=1, page_size=1)
        return total

    def fetch_all_matching(
        self,
        doc_filter: DocumentFilter | None = None,
        *,
        export_all: bool = False,
        sort_by: str = "issue_date",
        sort_desc: bool = True,
    ) -> tuple[list[DocumentRecord], dict[int, str]]:
        """Fetch every matching document across all pages (never truncated by UI pagination)."""
        repo_filter = None if (export_all or doc_filter is None) else doc_filter.to_repo_dict()
        chunk_size = 1000
        page = 1
        all_docs: list[DocumentRecord] = []

        while True:
            rows, total = self.doc_repo.query_documents(
                repo_filter,
                page=page,
                page_size=chunk_size,
                sort_by=sort_by,
                sort_desc=sort_desc,
            )
            all_docs.extend(rows)
            if not rows or len(all_docs) >= total:
                break
            page += 1

        proj_map = {
            p.id: p.name for p in self.project_repo.list_projects() if p.id is not None
        }
        return all_docs, proj_map

    def export(
        self,
        request: ExcelExportRequest,
        *,
        progress_callback: Callable[[int, int], None] | None = None,
        cancellation_token: Any = None,
    ) -> ExcelExportResult:
        target_path = self.validate_output_path(request.output_path)
        docs, proj_map = self.fetch_all_matching(
            request.doc_filter,
            export_all=request.export_all,
            sort_by=request.sort_by,
            sort_desc=request.sort_desc,
        )
        if not docs:
            raise ExcelExportError("Không có dữ liệu phù hợp để xuất Excel.")

        selected_cols = (
            list(request.selected_columns)
            if request.selected_columns
            else [c.key for c in DEFAULT_EXPORT_COLUMNS]
        )
        options = ExportOptions(
            use_relative_links=request.use_relative_links,
            extra_options={
                "selected_columns": selected_cols,
                "project_names": proj_map,
                "include_audit_summary_sheet": bool(request.include_audit_summary_sheet),
            },
        )
        saved_path = self.exporter.export(
            docs,
            target_path,
            options=options,
            selected_columns=selected_cols,
            project_names=proj_map,
            progress_callback=progress_callback,
            cancellation_token=cancellation_token,
        )
        return ExcelExportResult(
            output_path=saved_path,
            exported_count=len(docs),
            column_count=len(selected_cols),
        )
