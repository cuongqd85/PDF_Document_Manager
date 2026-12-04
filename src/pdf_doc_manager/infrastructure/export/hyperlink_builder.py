"""Safe read-only PDF hyperlink builder respecting Windows Unicode paths, subst drives, and Google Drive states."""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path
from typing import Any, Callable

from pdf_doc_manager.domain.enums import FileSyncState
from pdf_doc_manager.domain.models import DocumentRecord
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    get_windows_short_path,
    resolve_real_windows_path,
    to_windows_long_path,
)

MAX_EXCEL_HYPERLINK_LENGTH = 255


def format_excel_hyperlink_formula(target_path: str, label: str = "Mở PDF") -> str:
    """Build Excel `=HYPERLINK("...", "Mở PDF")` formula escaping any embedded quotes."""
    safe_target = unicodedata.normalize("NFC", target_path).replace('"', '""')
    safe_label = (label or "Mở PDF").replace('"', '""')
    return f'=HYPERLINK("{safe_target}", "{safe_label}")'


def resolve_excel_link_target(
    raw_path: Path | str,
    *,
    label: str = "Mở PDF",
    output_path: Path | None = None,
    use_relative: bool = False,
    dos_device_query: Callable[[str], str | None] | None = None,
    short_path_getter: Callable[[Path | str], str | None] | None = None,
) -> tuple[str | None, str]:
    """Resolve raw Windows Unicode path (no `file:///`, no percent-encoding) with >255-char handling.

    - Decodes `subst` virtual drives into their real underlying Windows path.
    - If `len(target) <= 255`: returns `(unicode_windows_path, label)` for `cell.hyperlink`.
    - If `len(target) > 255`: attempts `GetShortPathNameW`; if shortened to `<= 255`, returns
      `(short_path, label)`, otherwise returns `(None, '=HYPERLINK("...", "...")')`.
    """
    raw_str = str(raw_path or "").strip()
    if not raw_str:
        return None, "Chưa có đường dẫn"

    resolved_str = resolve_real_windows_path(raw_str, dos_device_query=dos_device_query)
    try:
        exists = os.path.exists(to_windows_long_path(resolved_str)) or os.path.exists(
            to_windows_long_path(raw_str)
        )
    except OSError:
        return None, "Đường dẫn không hợp lệ"

    if not exists:
        return None, "Không tìm thấy file"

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
        return target_str, label

    short_fn = short_path_getter if short_path_getter is not None else get_windows_short_path
    short_target = short_fn(resolved_str)
    if short_target and 0 < len(short_target) <= MAX_EXCEL_HYPERLINK_LENGTH:
        return short_target, label

    return None, format_excel_hyperlink_formula(target_str, label)


def apply_excel_hyperlink_cell(
    cell: Any,
    target: str | None,
    display: str,
    *,
    link_font: Any,
    muted_font: Any | None = None,
) -> None:
    """Write either direct `cell.hyperlink` (<=255 chars) or `=HYPERLINK(...)` formula to an OpenPyXL cell."""
    if target:
        if len(target) > MAX_EXCEL_HYPERLINK_LENGTH:
            cell.hyperlink = None
            cell.value = format_excel_hyperlink_formula(target, display)
        else:
            cell.value = display
            cell.hyperlink = target
        cell.font = link_font
    elif display.startswith("=HYPERLINK("):
        cell.hyperlink = None
        cell.value = display
        cell.font = link_font
    else:
        cell.hyperlink = None
        cell.value = display
        if muted_font is not None:
            cell.font = muted_font


def build_pdf_hyperlink(
    doc: DocumentRecord,
    *,
    output_path: Path,
    use_relative: bool = False,
    dos_device_query: Callable[[str], str | None] | None = None,
    short_path_getter: Callable[[Path | str], str | None] | None = None,
) -> tuple[str | None, str]:
    """Return `(hyperlink_target_or_none, cell_display_or_formula)` without opening/downloading PDFs."""
    state = doc.file_sync_state
    if state == FileSyncState.ONLINE_ONLY:
        return None, "Chỉ trên Cloud (ONLINE_ONLY)"
    if state == FileSyncState.SYNCING:
        return None, "Đang đồng bộ (SYNCING)"
    if state == FileSyncState.LOCKED:
        return None, "Đang bị khóa (LOCKED)"
    if state == FileSyncState.MISSING:
        return None, "Không tìm thấy file (MISSING)"
    if state == FileSyncState.ERROR:
        return None, "Lỗi truy cập (ERROR)"

    raw_path = (doc.file_path or "").strip()
    if not raw_path:
        return None, "Chưa có đường dẫn"

    return resolve_excel_link_target(
        raw_path,
        label="Mở PDF",
        output_path=output_path,
        use_relative=use_relative,
        dos_device_query=dos_device_query,
        short_path_getter=short_path_getter,
    )
