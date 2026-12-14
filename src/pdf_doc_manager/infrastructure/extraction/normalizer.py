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


# ---------------------------------------------------------------------------
# Document Language Normalization & Detection (TQ / VN / EN / TQ-VN / EN-VN)
# ---------------------------------------------------------------------------
CANONICAL_DOCUMENT_LANGUAGES: frozenset[str] = frozenset(
    {"TQ", "VN", "EN", "TQ-VN", "EN-VN", "TQ-EN", "JP", "KR", "FR", "DE", "RU"}
)

_LANG_ALIAS_MAP: dict[str, str] = {
    "TQ": "TQ",
    "CN": "TQ",
    "ZH": "TQ",
    "ZH-CN": "TQ",
    "ZH-TW": "TQ",
    "ZH-HANS": "TQ",
    "ZH-HANT": "TQ",
    "CHINESE": "TQ",
    "TIENG TRUNG": "TQ",
    "TRUNG": "TQ",
    "TRUNG QUOC": "TQ",
    "HAN": "TQ",
    "VN": "VN",
    "VI": "VN",
    "VI-VN": "VN",
    "VIE": "VN",
    "VIETNAMESE": "VN",
    "TIENG VIET": "VN",
    "VIET": "VN",
    "EN": "EN",
    "ENG": "EN",
    "EN-US": "EN",
    "EN-GB": "EN",
    "ENGLISH": "EN",
    "TIENG ANH": "EN",
    "ANH": "EN",
    "TQ-VN": "TQ-VN",
    "VN-TQ": "TQ-VN",
    "CN-VN": "TQ-VN",
    "VN-CN": "TQ-VN",
    "ZH-VI": "TQ-VN",
    "ZH-VN": "TQ-VN",
    "TRUNG-VIET": "TQ-VN",
    "TRUNG VIET": "TQ-VN",
    "VIET-TRUNG": "TQ-VN",
    "EN-VN": "EN-VN",
    "VN-EN": "EN-VN",
    "EN-VI": "EN-VN",
    "VI-EN": "EN-VN",
    "ANH-VIET": "EN-VN",
    "ANH VIET": "EN-VN",
    "VIET-ANH": "EN-VN",
    "TQ-EN": "TQ-EN",
    "EN-TQ": "TQ-EN",
    "CN-EN": "TQ-EN",
    "EN-CN": "TQ-EN",
    "ZH-EN": "TQ-EN",
    "JP": "JP",
    "JA": "JP",
    "JAPANESE": "JP",
    "TIENG NHAT": "JP",
    "KR": "KR",
    "KO": "KR",
    "KOREAN": "KR",
    "TIENG HAN": "KR",
    "FR": "FR",
    "FRENCH": "FR",
    "TIENG PHAP": "FR",
    "DE": "DE",
    "GERMAN": "DE",
    "TIENG DUC": "DE",
    "RU": "RU",
    "RUSSIAN": "RU",
    "TIENG NGA": "RU",
}

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_VN_DIACRITIC_RE = re.compile(
    r"[ăâđêôơưĂÂĐÊÔƠƯàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ"
    r"ÀÁẢÃẠẰẮẲẴẶẦẤẨẪẬÈÉẺẼẸỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌỒỐỔỖỘỜỚỞỠỢÙÚỦŨỤỪỨỬỮỰỲÝỶỸỴ]"
)
_EN_TECH_WORD_RE = re.compile(
    r"\b(?:standard|code|design|railway|railways|specification|specifications|bridge|culvert|"
    r"tunnel|track|subgrade|electrification|signalling|requirements|general|part|system|systems|"
    r"management|quality|safety|eurocode|applications|construction|acceptance|concrete|steel|"
    r"for|and|the|of|with|in|on)\b",
    re.IGNORECASE,
)
_VN_ASCII_WORD_RE = re.compile(
    r"\b(?:quy|pham|tieu|chuan|thiet|ke|thi|cong|nghiem|thu|duong|sat|cau|cong|ham|nen|"
    r"khao|sat|dia|chat|dien|khi|hoa|he|thong|bao|tri|phuong|phap|nghien|cuu|kha|thi|quoc|gia)\b",
    re.IGNORECASE,
)
_PATH_TAG_PAREN_RE = re.compile(
    r"\(\s*(TQ-VN|EN-VN|TQ-EN|CN-VN|TQ|CN|VN|EN|JP|KR|FR|DE|RU)\s*\)",
    re.IGNORECASE,
)
_PATH_LANG_TOKEN_RE = re.compile(
    r"(?:^|[^A-Z0-9])(TQ-VN|EN-VN|TQ-EN|CN-VN|BAN\s+TIENG\s+TRUNG|TIENG\s+TRUNG|CHINESE|"
    r"BAN\s+TIENG\s+VIET|BAN\s+DICH(?:\s+TIENG\s+VIET)?|TIENG\s+VIET|VIETNAMESE|"
    r"BAN\s+TIENG\s+ANH|TIENG\s+ANH|ENGLISH|"
    r"SONG\s+NGU\s+TRUNG\s*[\-\s]\s*VIET|SONG\s+NGU\s+ANH\s*[\-\s]\s*VIET)(?:[^A-Z0-9]|$)",
    re.IGNORECASE,
)


def normalize_document_language(raw: str | None) -> str | None:
    """Normalize a language label (`zh`, `CN`, `Tiếng Trung`, `vi`, `EN`, `TQ-VN`...) to canonical tag (`TQ`, `VN`, `EN`, `TQ-VN`, `EN-VN`)."""
    txt = to_matching_upper(raw or "").strip(" ()[]_-")
    if not txt:
        return None
    txt_compact = re.sub(r"\s*[/,&+]\s*", "-", txt)
    txt_compact = re.sub(r"\s*-\s*", "-", txt_compact)
    return _LANG_ALIAS_MAP.get(txt_compact) or _LANG_ALIAS_MAP.get(txt)


def _detect_lang_from_path(source_path: str | Path | None) -> str | None:
    if not source_path:
        return None
    p = Path(str(source_path))
    # 1. Explicit parenthesized tag in filename itself has priority over folder name
    m_fn = _PATH_TAG_PAREN_RE.search(p.stem)
    if m_fn:
        norm = normalize_document_language(m_fn.group(1))
        if norm:
            return norm
    # 2. Check filename, then parent folder names (nearest folder first)
    candidates = [p.stem] + [part for part in reversed(p.parts[:-1])]
    for seg in candidates:
        up = to_matching_upper(seg)
        if not up:
            continue
        m_cue = _PATH_LANG_TOKEN_RE.search(up)
        if m_cue:
            tok = re.sub(r"\s+", " ", m_cue.group(1)).upper()
            if "TRUNG" in tok and "VIET" in tok:
                return "TQ-VN"
            if "ANH" in tok and "VIET" in tok:
                return "EN-VN"
            if any(k in tok for k in ("TRUNG", "CHINESE", "CN-VN")):
                return "TQ-VN" if "VN" in tok else "TQ"
            if any(k in tok for k in ("VIET", "BAN DICH")):
                return "VN"
            if any(k in tok for k in ("ANH", "ENGLISH")):
                return "EN"
            norm = normalize_document_language(tok)
            if norm:
                return norm
    return None


def _detect_lang_from_text_script(text: str | None, *, strict_bilingual: bool = True) -> str | None:
    raw = (text or "").strip()
    if not raw:
        return None
    cjk_n = len(_CJK_CHAR_RE.findall(raw))
    vn_n = len(_VN_DIACRITIC_RE.findall(raw))
    if cjk_n >= 4 and vn_n >= 4:
        return "TQ-VN"
    if cjk_n >= 3:
        return "TQ"
    if vn_n >= 2:
        return "VN"
    en_hits = len(_EN_TECH_WORD_RE.findall(raw))
    vn_ascii_hits = len(_VN_ASCII_WORD_RE.findall(raw))
    if en_hits >= 2 and vn_ascii_hits == 0:
        return "EN"
    if vn_ascii_hits >= 2 and en_hits == 0:
        return "VN"
    if strict_bilingual and en_hits > vn_ascii_hits and en_hits >= 3:
        return "EN"
    return None


def detect_document_language(
    *,
    explicit_lang: str | None = None,
    page_text: str | None = None,
    summary: str | None = None,
    issuer_name: str | None = None,
    source_path: str | Path | None = None,
    std_code: str | None = None,
) -> str | None:
    """Resolve canonical standard/document language tag (`TQ`, `VN`, `EN`, `TQ-VN`, `EN-VN`).

    Precedence:
      1. Explicit language (from AI Vision cover inspection or saved `pdf_metadata["document_language"]`).
      2. Raw Page 1 text script (Hanzi vs Vietnamese diacritics vs English prose).
      3. Filename / parent folder language cues (e.g. `Ban tieng Trung`, `Ban dich`, `(TQ)`, `(VN)`, `(EN)`).
      4. Summary + issuer script (Vietnamese diacritics / Hanzi / English).
      5. Standard code family fallback (`TCVN`/`QCVN`/`TCXD`/`TCCS`/`TCN` -> `VN`; `ISO`/`IEC`/`EN`/`UIC`/`ASTM`/`DIN`/`JIS` -> `EN`).
    """
    norm_explicit = normalize_document_language(explicit_lang)
    if norm_explicit:
        return norm_explicit

    from_page = _detect_lang_from_text_script(page_text)
    if from_page:
        return from_page

    from_path = _detect_lang_from_path(source_path)
    if from_path:
        return from_path

    combined_meta = " ".join(p for p in (summary, issuer_name) if p)
    from_meta = _detect_lang_from_text_script(combined_meta)
    if from_meta:
        return from_meta

    code_up = (std_code or "").strip().upper()
    if code_up:
        if re.match(r"^(?:TCVN|QCVN|TCXDVN|TCXD|TCCS|\d{2}\s*TCN)\b", code_up):
            return "VN"
        if re.match(r"^(?:ISO|IEC|BS\s+EN|EN|UIC|ASTM|AASHTO|AREMA|DIN|JIS)\b", code_up):
            return "EN"
    return None
