"""Offline Excel (.xlsx) export package."""

from pdf_doc_manager.infrastructure.export.excel_exporter import (
    COLUMN_SPEC_BY_KEY,
    DEFAULT_EXPORT_COLUMNS,
    ExcelColumnSpec,
    ExcelExportError,
    OpenPyxlExcelExporter,
)
from pdf_doc_manager.infrastructure.export.hyperlink_builder import (
    MAX_EXCEL_HYPERLINK_LENGTH,
    apply_excel_hyperlink_cell,
    build_pdf_hyperlink,
    format_excel_hyperlink_formula,
    resolve_excel_link_target,
)

__all__ = [
    "COLUMN_SPEC_BY_KEY",
    "DEFAULT_EXPORT_COLUMNS",
    "ExcelColumnSpec",
    "ExcelExportError",
    "MAX_EXCEL_HYPERLINK_LENGTH",
    "OpenPyxlExcelExporter",
    "apply_excel_hyperlink_cell",
    "build_pdf_hyperlink",
    "format_excel_hyperlink_formula",
    "resolve_excel_link_target",
]
