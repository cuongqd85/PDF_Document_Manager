"""Offline Excel (.xlsx) export package."""

from pdf_doc_manager.infrastructure.export.cell_sanitizer import (
    EXCEL_MAX_CELL_UTF16,
    append_safe_row,
    needs_quote_prefix,
    sanitize_excel_text,
    save_workbook_atomic,
    write_safe_excel_text_cell,
)
from pdf_doc_manager.infrastructure.export.excel_exporter import (
    COLUMN_SPEC_BY_KEY,
    DEFAULT_EXPORT_COLUMNS,
    ExcelColumnSpec,
    ExcelExportError,
    OpenPyxlExcelExporter,
)
from pdf_doc_manager.infrastructure.export.hyperlink_builder import (
    LONG_PATH_FALLBACK_TEXT,
    MAX_EXCEL_HYPERLINK_LENGTH,
    ExcelLink,
    apply_excel_hyperlink_cell,
    apply_excel_link,
    build_pdf_excel_link,
    build_pdf_hyperlink,
    format_excel_hyperlink_formula,
    resolve_excel_link,
    resolve_excel_link_target,
)

__all__ = [
    "COLUMN_SPEC_BY_KEY",
    "DEFAULT_EXPORT_COLUMNS",
    "EXCEL_MAX_CELL_UTF16",
    "ExcelColumnSpec",
    "ExcelExportError",
    "ExcelLink",
    "LONG_PATH_FALLBACK_TEXT",
    "MAX_EXCEL_HYPERLINK_LENGTH",
    "OpenPyxlExcelExporter",
    "append_safe_row",
    "apply_excel_hyperlink_cell",
    "apply_excel_link",
    "build_pdf_excel_link",
    "build_pdf_hyperlink",
    "format_excel_hyperlink_formula",
    "needs_quote_prefix",
    "resolve_excel_link",
    "resolve_excel_link_target",
    "sanitize_excel_text",
    "save_workbook_atomic",
    "write_safe_excel_text_cell",
]
