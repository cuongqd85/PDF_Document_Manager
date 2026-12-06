"""Safe OOXML Excel text cell sanitization, formula-injection escaping, and atomic workbook save."""

from __future__ import annotations

import contextlib
import os
import re
import tempfile
import time
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Any, Sequence

# XML 1.0 illegal control characters + DEL + UTF-16 lone surrogates + non-characters U+FFFE/U+FFFF
_ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")

# Invisible Unicode prefix characters that could hide a leading formula trigger
_INVISIBLE_PREFIX = "\u200b\u200c\u200d\u2060\ufeff"

# ASCII + full-width / mathematical formula triggers
_FORMULA_TRIGGERS = frozenset("=+-@\uff1d\uff0b\uff0d\uff20\ufe62\ufe63\ufe66\u2212")

EXCEL_MAX_CELL_UTF16 = 32_767


def _truncate_utf16(text: str, limit: int = EXCEL_MAX_CELL_UTF16) -> str:
    """Truncate text so its UTF-16 code unit count never exceeds Excel's 32,767-unit cap."""
    if len(text) * 2 <= limit:
        return text
    units = 0
    for idx, ch in enumerate(text):
        units += 2 if ord(ch) > 0xFFFF else 1
        if units > limit - 1:
            return text[:idx] + "\u2026"
    return text


def sanitize_excel_text(value: Any) -> str:
    """Normalize NFC, unify newlines, strip XML-illegal/surrogate chars, and enforce UTF-16 limit."""
    text = "" if value is None else str(value)
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = _ILLEGAL_XML_RE.sub("", text)
    return _truncate_utf16(text)


def needs_quote_prefix(text: str) -> bool:
    """Return True if text begins (ignoring Unicode/invisible whitespace) with a formula trigger."""
    stripped = text.lstrip().lstrip(_INVISIBLE_PREFIX).lstrip()
    return bool(stripped) and stripped[0] in _FORMULA_TRIGGERS


def write_safe_excel_text_cell(
    cell: Any,
    value: Any,
    *,
    force_quote_prefix: bool = False,
) -> str:
    """Write a text cell with explicit data_type='s' and ECMA-376 quotePrefix escaping when needed.

    Preserves exact visual formatting (no visible leading apostrophe in Excel) while preventing
    OOXML <f> formula emission and F2+Enter formula re-interpretation on =, +, -, @ prefixes.
    """
    text = sanitize_excel_text(value)
    cell.value = text
    # MUST come AFTER assigning cell.value because openpyxl Cell._bind_value flips '=...' to 'f'
    cell.data_type = "s"
    if force_quote_prefix or needs_quote_prefix(text):
        cell.quotePrefix = True
    return text


def append_safe_row(ws: Any, values: Sequence[object]) -> int:
    """Append a row without ws.append() auto-parsing strings starting with '=' as formulas."""
    row_idx = ws.max_row + 1
    for col_idx, val in enumerate(values, start=1):
        cell = ws.cell(row=row_idx, column=col_idx)
        if isinstance(val, (int, float, date, datetime)) and not isinstance(val, bool):
            cell.value = val
        else:
            write_safe_excel_text_cell(cell, val)
    return row_idx


def save_workbook_atomic(wb: Any, dest: Path, *, retries: int = 3) -> None:
    """Save an openpyxl workbook atomically via unique temp file, fsync, and retryable os.replace."""
    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Prefix '~pdm_' avoids Microsoft Excel's '~$' lock-file convention
    fd, tmp_name = tempfile.mkstemp(prefix="~pdm_", suffix=".xlsx.tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            wb.save(fh)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(max(1, retries)):
            try:
                os.replace(tmp_name, target)
                return
            except PermissionError:
                if attempt == retries - 1:
                    raise
                time.sleep(0.3 * (attempt + 1))
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name)
