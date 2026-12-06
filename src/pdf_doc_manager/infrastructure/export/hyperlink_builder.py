"""Safe read-only PDF hyperlink builder respecting Windows Unicode paths, subst drives, and Google Drive states."""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal

from pdf_doc_manager.domain.enums import FileSyncState
from pdf_doc_manager.domain.models import DocumentRecord
from pdf_doc_manager.infrastructure.export.cell_sanitizer import (
    sanitize_excel_text,
    write_safe_excel_text_cell,
)
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    get_windows_short_path,
    resolve_real_windows_path,
    to_windows_long_path,
)

MAX_EXCEL_HYPERLINK_LENGTH = 255
LONG_PATH_FALLBACK_TEXT = "Đường dẫn quá dài (>255 ký tự) – mở từ ứng dụng"


@dataclass(frozen=True, slots=True)
class ExcelLink:
    """Explicitly typed Excel link descriptor preventing text/formula type confusion."""

    kind: Literal["hyperlink", "formula", "text"]
    target: str | None = None
    display: str = ""
    formula: str | None = None


def _xl_literal(raw: str) -> str:
    """Encode a string literal for Excel formulas, splitting into <=255-char chunks before quote escaping."""
    clean = sanitize_excel_text(raw).replace("\n", "")
    chunks = [clean[i : i + MAX_EXCEL_HYPERLINK_LENGTH] for i in range(0, len(clean), MAX_EXCEL_HYPERLINK_LENGTH)] or [""]
    return "&".join('"' + chunk.replace('"', '""') + '"' for chunk in chunks)


def format_excel_hyperlink_formula(target_path: str, label: str = "Mở PDF") -> str:
    """Build Excel `=HYPERLINK(...)` formula with safe literal chunking and quote escaping."""
    norm_target = unicodedata.normalize("NFC", target_path or "")
    return f"=HYPERLINK({_xl_literal(norm_target)}, {_xl_literal(label or 'Mở PDF')})"


def resolve_excel_link(
    raw_path: Path | str,
    *,
    label: str = "Mở PDF",
    output_path: Path | None = None,
    use_relative: bool = False,
    dos_device_query: Callable[[str], str | None] | None = None,
    short_path_getter: Callable[[Path | str], str | None] | None = None,
) -> ExcelLink:
    """Resolve raw Windows Unicode path into an explicitly typed ExcelLink.

    Verified on Microsoft Excel 16: both native hyperlinks and `=HYPERLINK(...)` `link_location`
    fail/return `#VALUE!` above 255 characters (even when chunked with `&`). When a path exceeds
    255 chars and cannot be shortened via relative path or `GetShortPathNameW`, fall back cleanly
    to `kind="text"` so Excel never shows `#VALUE!` or triggers workbook repair.
    """
    raw_str = str(raw_path or "").strip()
    if not raw_str:
        return ExcelLink(kind="text", display="Chưa có đường dẫn")

    resolved_str = resolve_real_windows_path(raw_str, dos_device_query=dos_device_query)
    try:
        exists = os.path.exists(to_windows_long_path(resolved_str)) or os.path.exists(
            to_windows_long_path(raw_str)
        )
    except OSError:
        return ExcelLink(kind="text", display="Đường dẫn không hợp lệ")

    if not exists:
        return ExcelLink(kind="text", display="Không tìm thấy file")

    target_str = resolved_str
    if use_relative and output_path is not None:
        try:
            base_dir = resolve_real_windows_path(
                output_path.parent, dos_device_query=dos_device_query
            )
            target_str = unicodedata.normalize("NFC", os.path.relpath(resolved_str, start=base_dir))
        except ValueError:
            target_str = resolved_str

    if len(target_str) <= MAX_EXCEL_HYPERLINK_LENGTH:
        return ExcelLink(kind="hyperlink", target=target_str, display=label)

    # Try relative path even when use_relative=False if output_path is nearby and fits <=255
    if output_path is not None and not use_relative:
        try:
            base_dir = resolve_real_windows_path(
                output_path.parent, dos_device_query=dos_device_query
            )
            rel_candidate = unicodedata.normalize(
                "NFC", os.path.relpath(resolved_str, start=base_dir)
            )
            if 0 < len(rel_candidate) <= MAX_EXCEL_HYPERLINK_LENGTH:
                return ExcelLink(kind="hyperlink", target=rel_candidate, display=label)
        except ValueError:
            pass

    short_fn = short_path_getter if short_path_getter is not None else get_windows_short_path
    short_target = short_fn(resolved_str)
    if short_target and 0 < len(short_target) <= MAX_EXCEL_HYPERLINK_LENGTH:
        return ExcelLink(kind="hyperlink", target=short_target, display=label)

    # Excel 16 evaluates =HYPERLINK(>255) to #VALUE!; fall back cleanly to muted text
    return ExcelLink(kind="text", display=LONG_PATH_FALLBACK_TEXT)


def resolve_excel_link_target(
    raw_path: Path | str,
    *,
    label: str = "Mở PDF",
    output_path: Path | None = None,
    use_relative: bool = False,
    dos_device_query: Callable[[str], str | None] | None = None,
    short_path_getter: Callable[[Path | str], str | None] | None = None,
) -> tuple[str | None, str]:
    """Legacy tuple wrapper over ``resolve_excel_link`` returning ``(target_or_none, display)``."""
    link = resolve_excel_link(
        raw_path,
        label=label,
        output_path=output_path,
        use_relative=use_relative,
        dos_device_query=dos_device_query,
        short_path_getter=short_path_getter,
    )
    if link.kind == "hyperlink":
        return link.target, link.display
    if link.kind == "formula" and link.formula:
        return None, link.formula
    return None, link.display


def apply_excel_link(
    cell: Any,
    link: ExcelLink,
    *,
    link_font: Any,
    muted_font: Any | None = None,
) -> None:
    """Write a typed ``ExcelLink`` to an OpenPyXL cell with zero text/formula confusion."""
    cell.hyperlink = None
    if link.kind == "hyperlink" and link.target:
        write_safe_excel_text_cell(cell, link.display)
        cell.hyperlink = link.target
        cell.font = link_font
    elif link.kind == "formula" and link.formula:
        cell.value = link.formula
        cell.font = link_font
    else:
        write_safe_excel_text_cell(cell, link.display)
        if muted_font is not None:
            cell.font = muted_font


def apply_excel_hyperlink_cell(
    cell: Any,
    target: str | None,
    display: str,
    *,
    link_font: Any,
    muted_font: Any | None = None,
) -> None:
    """Legacy wrapper delegating to ``apply_excel_link`` without treating arbitrary display text as formula."""
    if target and len(target) <= MAX_EXCEL_HYPERLINK_LENGTH:
        link = ExcelLink(kind="hyperlink", target=target, display=display)
    elif target and len(target) > MAX_EXCEL_HYPERLINK_LENGTH:
        link = ExcelLink(kind="text", display=LONG_PATH_FALLBACK_TEXT)
    else:
        link = ExcelLink(kind="text", display=display)
    apply_excel_link(cell, link, link_font=link_font, muted_font=muted_font)


def build_pdf_excel_link(
    doc: DocumentRecord,
    *,
    output_path: Path,
    use_relative: bool = False,
    dos_device_query: Callable[[str], str | None] | None = None,
    short_path_getter: Callable[[Path | str], str | None] | None = None,
) -> ExcelLink:
    """Return a typed ``ExcelLink`` for ``doc`` without opening or downloading cloud placeholders."""
    state = doc.file_sync_state
    if state == FileSyncState.ONLINE_ONLY:
        return ExcelLink(kind="text", display="Chỉ trên Cloud (ONLINE_ONLY)")
    if state == FileSyncState.SYNCING:
        return ExcelLink(kind="text", display="Đang đồng bộ (SYNCING)")
    if state == FileSyncState.LOCKED:
        return ExcelLink(kind="text", display="Đang bị khóa (LOCKED)")
    if state == FileSyncState.MISSING:
        return ExcelLink(kind="text", display="Không tìm thấy file (MISSING)")
    if state == FileSyncState.ERROR:
        return ExcelLink(kind="text", display="Lỗi truy cập (ERROR)")

    raw_path = (doc.file_path or "").strip()
    if not raw_path:
        return ExcelLink(kind="text", display="Chưa có đường dẫn")

    return resolve_excel_link(
        raw_path,
        label="Mở PDF",
        output_path=output_path,
        use_relative=use_relative,
        dos_device_query=dos_device_query,
        short_path_getter=short_path_getter,
    )


def build_pdf_hyperlink(
    doc: DocumentRecord,
    *,
    output_path: Path,
    use_relative: bool = False,
    dos_device_query: Callable[[str], str | None] | None = None,
    short_path_getter: Callable[[Path | str], str | None] | None = None,
) -> tuple[str | None, str]:
    """Return ``(hyperlink_target_or_none, cell_display)`` without opening/downloading PDFs."""
    link = build_pdf_excel_link(
        doc,
        output_path=output_path,
        use_relative=use_relative,
        dos_device_query=dos_device_query,
        short_path_getter=short_path_getter,
    )
    if link.kind == "hyperlink":
        return link.target, link.display
    if link.kind == "formula" and link.formula:
        return None, link.formula
    return None, link.display
