"""Unicode, whitespace, accent-stripping, and dictionary helpers (never alters stored original text)."""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

from pdf_doc_manager.config import detect_resource_root

_MULTI_SPACE_RE = re.compile(r"[ \t\r\f\v]+")


def normalize_unicode_nfc(text: str) -> str:
    """Normalize text to Unicode NFC while preserving original characters and accents."""
    return unicodedata.normalize("NFC", text or "")


def normalize_whitespace_preserve_lines(text: str) -> str:
    """Collapse excessive inline spaces/tabs while keeping line structure intact."""
    nfc = normalize_unicode_nfc(text)
    lines = [_MULTI_SPACE_RE.sub(" ", ln).strip() for ln in nfc.splitlines()]
    return "\n".join(lines).strip()


def normalize_inline_whitespace(text: str) -> str:
    """Normalize all whitespace runs into single spaces."""
    return _MULTI_SPACE_RE.sub(" ", normalize_unicode_nfc(text).replace("\n", " ")).strip()


def strip_accents(text: str) -> str:
    """Strip Vietnamese diacritics for accent-insensitive matching ONLY."""
    if not text:
        return ""
    nfc = normalize_unicode_nfc(text).replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", nfc)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def to_matching_upper(text: str) -> str:
    """Return accent-stripped, single-spaced uppercase string for rule/dictionary matching."""
    return _MULTI_SPACE_RE.sub(" ", strip_accents(text)).strip().upper()


def to_matching_lower(text: str) -> str:
    """Return accent-stripped, single-spaced lowercase string for keyword/alias matching."""
    return to_ascii_lower(text)


def to_ascii_lower(text: str) -> str:
    return _MULTI_SPACE_RE.sub(" ", strip_accents(text)).strip().lower()


def dictionaries_dir() -> Path:
    return detect_resource_root() / "dictionaries"


@lru_cache(maxsize=16)
def load_dictionary(filename: str) -> dict[str, Any]:
    """Load a JSON dictionary from resources/dictionaries/."""
    path = dictionaries_dir() / filename
    if not path.is_file():
        raise FileNotFoundError(f"Không tìm thấy từ điển: {path}")
    return json.loads(path.read_text(encoding="utf-8"))
