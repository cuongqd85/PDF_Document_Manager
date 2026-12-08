"""Standardized administrative & engineering file renamer and Ban QLDA archive filer (v1.1.0).

Supports customizable naming tokens (`[Ngày]`, `[Loại VB]`, `[Số hiệu]`, `[Cơ quan]`, `[Trích yếu]`)
and 3 save modes:
  1. `IN_PLACE`: Rename directly in the original folder (updating SQLite + FTS5 + AuditLog).
  2. `COPY_TO_FOLDER`: Copy & rename to a target folder (original files untouched).
  3. `ARCHIVE_BAN_QLDA`: Copy or Move into standard Ban QLDA archive subfolders:
     `01_Phap_ly`, `02_Thiet_ke_Du_toan`, `03_Dau_thau_Hop_dong`,
     `04_Thi_cong_QLCL`, `05_Thanh_quyet_toan`, `06_GPMB`.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Sequence

from pdf_doc_manager.config import AutoRenameConfig
from pdf_doc_manager.constants import (
    ALL_RENAME_TOKENS,
    BAN_QLDA_ARCHIVE_FOLDERS,
    DEFAULT_RENAME_TOKENS,
    META_EXTRACTED_SHA256_KEY,
    META_PIPELINE_VERSION_KEY,
    RENAME_DATE_FMT_DOT,
    RENAME_DATE_FMT_ISO,
    RENAME_DATE_FMT_YYMMDD,
    RENAME_DATE_FMT_YYYYMMDD,
    RENAME_TOKEN_DATE,
    RENAME_TOKEN_DOC_NUMBER,
    RENAME_TOKEN_DOC_TYPE,
    RENAME_TOKEN_ISSUER,
    RENAME_TOKEN_SUMMARY,
    SAVE_MODE_ARCHIVE_BAN_QLDA,
    SAVE_MODE_COPY_TO_FOLDER,
    SAVE_MODE_IN_PLACE,
    SUPPORTED_RENAME_DATE_FORMATS,
    SUPPORTED_RENAME_SEPARATORS,
)
from pdf_doc_manager.domain.models import ExtractionResult
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    strip_accents,
    to_matching_upper,
)

# Matches both legacy ISO (`2026-07-22_CV_...`) and compact Option A (`260722_CV_...`, `20260722_...`, `26.07.22_...`).
# Deliberately EXCLUDES placeholder `0000-00-00` from valid standardized filenames so legacy
# `0000-00-00_PLHD_...` / `0000-00-00_BB_...` files stay flagged as needing rename/re-extraction.
_STANDARD_DATE_PREFIX_VALID = (
    r"(?:"
    r"(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])|"
    r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|"
    r"\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|"
    r"\d{2}\.(?:0[1-9]|1[0-2])\.(?:0[1-9]|[12]\d|3[01])"
    r")"
)
_STANDARD_DATE_PREFIX = (
    r"(?:"
    r"(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])|"
    r"0000-00-00|"
    r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|"
    r"\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|"
    r"\d{2}\.(?:0[1-9]|1[0-2])\.(?:0[1-9]|[12]\d|3[01])"
    r")"
)
_STANDARD_FILENAME_RE = re.compile(
    rf"^(?:{_STANDARD_DATE_PREFIX_VALID}_[A-Za-z0-9\-\.]{{1,40}}_[^\s]+\.(?:pdf|docx?)|"
    rf"{_STANDARD_DATE_PREFIX_VALID} (?:[A-Z]{{2,6}} )?\d{{1,6}}-[A-Z0-9\-\.]{{2,30}} [A-Z][A-Za-z0-9\- ]+\.(?:pdf|docx?)|"
    rf"(?:PLHD|HD)_[A-Za-z0-9\-\.]{{1,40}}_[^\s]+\.(?:pdf|docx?))$",
)

_CONTRACT_DOC_TYPE_UPPERS: frozenset[str] = frozenset(
    {"HOP DONG", "PHU LUC HOP DONG", "CONTRACT"}
)
_MINUTES_DOC_TYPE_UPPERS: frozenset[str] = frozenset(
    {
        "BIEN BAN",
        "BIEN BAN LAM VIEC",
        "BIEN BAN NGHIEM THU",
        "BIEN BAN BAN GIAO",
        "BIEN BAN KIEM TRA",
        "BIEN BAN HOP",
        "MINUTES OF MEETING",
    }
)
_CONTRACT_MINUTES_FILENAME_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:"
    r"PLHD|PL[\-_ ]?HD|PHU\s*LUC\s*HOP\s*DONG|HOP\s*DONG|"
    r"HDMB|HDTC|HDTV|HDXL|HDKT|"
    r"BIEN\s*BAN|BBNT|BBLV|BBBG|BBKT|BBH|BB|HD"
    r")(?:[^A-Z0-9]|$)",
    re.IGNORECASE,
)


_TECHNICAL_DOSSIER_FILENAME_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:"
    r"BCNCKT|BCNCTKT|BCKTKT|BCKS|BCTT|HSTK|TKCS|TKKT|TKBVTC|BVTC|BTD|CDKT|HSMT|HSDT|BPTC|"
    r"BV|DT|TM|BT|"
    r"THUYET[\-_ ]?MINH|BAN[\-_ ]?TINH|BAN[\-_ ]?VE|DU[\-_ ]?TOAN|TIEN[\-_ ]?DO|"
    r"KHAO[\-_ ]?SAT|THAM[\-_ ]?TRA|TAP[\-_ ]?(?:I|II|III|IV|V|\d+)"
    r")(?:[^A-Z0-9]|$)",
    re.IGNORECASE,
)


def is_technical_dossier_doc(
    doc_type: str | None = None,
    file_name: str | Path | None = None,
) -> bool:
    """Return True when a document is a technical/engineering/bid dossier (cover page style)."""
    from pdf_doc_manager.domain.validation import is_technical_dossier_doc_type

    if is_technical_dossier_doc_type(doc_type):
        return True
    if file_name:
        stem_up = to_matching_upper(Path(str(file_name)).stem)
        if _TECHNICAL_DOSSIER_FILENAME_RE.search(stem_up):
            return True
    return False


def is_contract_or_minutes_doc(
    doc_type: str | None = None,
    file_name: str | Path | None = None,
    *,
    include_non_admin: bool = False,
    review_status: object | None = None,
) -> bool:
    """Return True when a document is a Contract, Addendum (PLHĐ), Minutes (Biên bản), or optionally non-admin."""
    up_type = to_matching_upper(doc_type or "")
    if up_type in _CONTRACT_DOC_TYPE_UPPERS or up_type in _MINUTES_DOC_TYPE_UPPERS:
        return True
    if include_non_admin:
        if up_type == "PHI VAN BAN":
            return True
        rev_val = (
            review_status.value
            if hasattr(review_status, "value")
            else str(review_status or "")
        )
        if rev_val == "SKIPPED_NON_TEXT":
            return True
    if file_name:
        stem_up = to_matching_upper(Path(str(file_name)).stem)
        if _CONTRACT_MINUTES_FILENAME_RE.search(stem_up):
            return True
        if include_non_admin and (
            stem_up.startswith("0000-00-00") or "_PVB_" in f"_{stem_up}_"
        ):
            return True
    return False


def is_standardized_filename(file_name: str | Path) -> bool:
    """Return True if `file_name` matches a standardized naming format (YYMMDD / YYYYMMDD / YYYY-MM-DD / YY.MM.DD)."""
    name = Path(str(file_name)).name
    if not name:
        return False
    return bool(_STANDARD_FILENAME_RE.match(name))


def is_document_renamed(
    file_name: str | Path,
    *,
    doc_id: int | None = None,
    renamed_doc_ids: set[int] | frozenset[int] | None = None,
) -> bool:
    """Return True if a document is already renamed/standardized (by filename pattern or active rename history)."""
    if is_standardized_filename(file_name):
        return True
    if doc_id is not None and renamed_doc_ids and int(doc_id) in renamed_doc_ids:
        return True
    return False


def is_document_unextracted(doc: object) -> bool:
    """Return True if a document has not yet completed metadata extraction or is awaiting/failed AI."""
    if getattr(doc, "content_extracted_at", None) is None:
        return True
    ai_status = str(getattr(doc, "ai_status", "COMPLETED") or "COMPLETED").upper()
    if ai_status in ("PENDING_AI", "FAILED_AI"):
        return True
    rev = getattr(doc, "review_status", None)
    rev_val = rev.value if hasattr(rev, "value") else str(rev or "")
    if rev_val in ("HUMAN_VERIFIED", "SKIPPED_NON_TEXT"):
        return False
    meta = getattr(doc, "pdf_metadata", None) or {}
    if isinstance(meta, dict) and (
        META_EXTRACTED_SHA256_KEY in meta or META_PIPELINE_VERSION_KEY in meta
    ):
        return False
    has_any_field = any(
        bool(str(getattr(doc, attr, "") or "").strip())
        for attr in ("doc_number", "issue_date", "doc_type", "summary", "issuer_name")
    )
    return not has_any_field


_LEADING_STD_DATE_RE = re.compile(rf"^{_STANDARD_DATE_PREFIX}[_ ]+")


def _strip_standard_prefix(stem: str, *, doc_type_code: str | None = None) -> str:
    """Strip a previously-generated `DATE_TYPE_NUMBER_` or repeated `TYPE_` prefix from a filename stem.

    Used only as the summary fallback so re-standardizing `2026-11-20_VB_KhongSo_BC_Nguon_tien`,
    `BC_PL10`, or legacy `VB_VB-VB-885-GN-dot-3` never embeds the stale date/type/number repeatedly.
    """
    raw = (stem or "").strip()
    if not raw:
        return raw
    known_codes = {c.upper() for c in _DOC_TYPE_CODE_MAP.values()} | {"VB"}
    target_code = (doc_type_code or "").strip().upper()

    m = _LEADING_STD_DATE_RE.match(raw)
    if m:
        rest = raw[m.end():]
        parts = [p for p in re.split(r"[_ ]+", rest) if p]
        code_set = known_codes | ({target_code} if target_code else set())
        if len(parts) > 1 and parts[0].upper() in code_set:
            first_code = parts[0].upper()
            while len(parts) > 1 and parts[0].upper() == first_code:
                parts = parts[1:]
        if len(parts) > 1 and (
            parts[0].upper() == "KHONGSO"
            or re.fullmatch(r"\d{1,6}-[A-Za-z0-9\-\.]+", parts[0])
        ):
            parts = parts[1:]
        cleaned = "_".join(parts).strip("_- ")
        return cleaned or raw

    # No date prefix: strip consecutive leading known doc-type codes (including stale/repeated codes
    # like `BCKS_BCKS-BCKS-BCKS-Tap-II-...` even when the newly classified `target_code` changed).
    all_codes = sorted(
        (known_codes | ({target_code} if target_code else set()) | {"PVB", "KHONGSO"}),
        key=len,
        reverse=True,
    )
    if all_codes:
        codes_alt = "|".join(re.escape(c) for c in all_codes)
        pat = re.compile(rf"^(?:(?:{codes_alt})[_\-\s]+)+", re.IGNORECASE)
        stripped = pat.sub("", raw).strip("_- ")
        if stripped:
            return stripped
    return raw


_DOC_TYPE_CODE_MAP: dict[str, str] = {
    "QUYET DINH": "QD",
    "CONG VAN": "CV",
    "TO TRINH": "TTr",
    "THONG BAO": "TB",
    "BAO CAO": "BC",
    "BAO CAO NGHIEN CUU KHA THI": "BCNCKT",
    "BAO CAO NGHIEN CUU TIEN KHA THI": "BCNCTKT",
    "BAO CAO KINH TE - KY THUAT": "BCKTKT",
    "BAO CAO KINH TE KY THUAT": "BCKTKT",
    "BAO CAO KHAO SAT": "BCKS",
    "BAO CAO THAM TRA": "BCTT",
    "BIEN BAN": "BB",
    "BIEN BAN LAM VIEC": "BBLV",
    "BIEN BAN NGHIEM THU": "BBNT",
    "BIEN BAN BAN GIAO": "BBBG",
    "BIEN BAN KIEM TRA": "BBKT",
    "BIEN BAN HOP": "BBH",
    "HOP DONG": "HD",
    "PHU LUC HOP DONG": "PLHD",
    "PHU LUC": "PL",
    "BAN VE": "BV",
    "CHI DAN KY THUAT": "CDKT",
    "DU TOAN / BANG GIA": "DT",
    "DU TOAN": "DT",
    "BANG GIA": "DT",
    "CHUNG CHI / CO-CQ": "CC",
    "CHUNG CHI": "CC",
    "GIAY MOI": "GM",
    "GIAY UY QUYEN": "GUQ",
    "KE HOACH": "KH",
    "CONG DIEN": "CD",
    "NGHI QUYET": "NQ",
    "CHI THI": "CT",
    "HUONG DAN": "HDN",
    "THONG TU": "TT",
    "CHUONG TRINH": "CTr",
    "HO SO DU THAU": "HSDT",
    "HO SO MOI THAU": "HSMT",
    "HO SO THIET KE": "HSTK",
    "THIET KE CO SO": "TKCS",
    "THIET KE KY THUAT": "TKKT",
    "THIET KE BAN VE THI CONG": "TKBVTC",
    "THUYET MINH THIET KE": "HSTK",
    "THUYET MINH": "TM",
    "BAN TINH": "BT",
    "BAN TINH KET CAU": "BT",
    "BANG TIEN DO": "BTD",
    "TIEN DO THI CONG": "BTD",
    "TIEN DO TONG THE": "BTD",
    "BIEN PHAP THI CONG": "BPTC",
    "LETTER": "LET",
    "MINUTES OF MEETING": "MoM",
    "REPORT": "RPT",
    "NOTICE": "NTC",
    "CONTRACT": "CTR",
}

_SUMMARY_LEAD_RE = re.compile(
    r"^(?:V/v|Ve\s+viec|Subject|Re)\s*[:\.\-]?\s*",
    re.IGNORECASE,
)
_SUMMARY_FILLER_LEAD_RE = re.compile(
    r"^(?:ve\s+cong\s+tac|ve\s+tinh\s+hinh|tinh\s+hinh\s+thuc\s+hien|bao\s+cao\s+tinh\s+hinh)\s+",
    re.IGNORECASE,
)
_TEMPLATE_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")
_NON_TOKEN_CHARS_RE = re.compile(r"[^A-Za-z0-9\-]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")
_MULTI_DASH_RE = re.compile(r"-+")
_MULTI_SPACE_RE = re.compile(r"\s+")

_ISSUER_SHORT_MAP: tuple[tuple[str, str], ...] = (
    ("BAN QUAN LY DU AN DUONG SAT", "BQLDADS"),
    ("BAN QUAN LY DU AN", "BQLDA"),
    ("UY BAN NHAN DAN", "UBND"),
    ("BO XAY DUNG", "BXD"),
    ("BO GIAO THONG VAN TAI", "BGTVT"),
    ("BO TAI CHINH", "BTC"),
    ("BO KE HOACH VA DAU TU", "BKHĐT"),
    ("SO XAY DUNG", "SXD"),
    ("SO TAI CHINH", "STC"),
    ("SO GIAO THONG VAN TAI", "SGTVT"),
    ("CUC DUONG SAT", "CDSVN"),
    ("KHO BAC NHA NUOC", "KBNN"),
    ("NGAN HANG TMCP", "NH"),
    ("NGAN HANG", "NH"),
)


def _slug_doc_type(doc_type: str | None) -> str:
    up = to_matching_upper(doc_type or "")
    if not up:
        return "VB"
    if up in _DOC_TYPE_CODE_MAP:
        return _DOC_TYPE_CODE_MAP[up]
    ascii_words = [w for w in re.split(r"[^A-Za-z0-9]+", strip_accents(doc_type or "")) if w]
    if not ascii_words:
        return "VB"
    if len(ascii_words) == 1:
        return ascii_words[0][:12]
    return "".join(w[0].upper() for w in ascii_words[:5])


def _slug_doc_number(doc_number: str | None, *, omit_empty: bool = True) -> str:
    raw = strip_accents(doc_number or "").strip()
    if not raw:
        return "" if omit_empty else "KhongSo"
    cleaned = raw.replace("/", "-").replace("\\", "-")
    cleaned = re.sub(r"[^A-Za-z0-9\-\.]+", "-", cleaned)
    cleaned = _MULTI_DASH_RE.sub("-", cleaned).strip("-.")
    if not cleaned:
        return "" if omit_empty else "KhongSo"
    return cleaned[:36]


def _doc_number_contains_type_code(doc_type_code: str, doc_number_slug: str) -> bool:
    """Return True when `doc_number_slug` already embeds `doc_type_code` (e.g. `125-QD-UBND` has `QD`)."""
    tc = re.sub(r"[^A-Za-z0-9]+", "", doc_type_code or "").upper()
    if not tc or not doc_number_slug:
        return False
    segments = [seg.upper() for seg in re.split(r"[^A-Za-z0-9]+", doc_number_slug) if seg]
    return tc in segments


_STAKEHOLDER_BRAND_MAP: tuple[tuple[str, str], ...] = (
    ("BAN QUAN LY DU AN", "Ban"),
    ("BAN QLDA", "Ban"),
    ("BQLDA", "Ban"),
    ("CHU DAU TU", "Ban"),
    ("VIET NAM THINH VUONG", "VPB"),
    ("VPBANK", "VPB"),
    ("VPB", "VPB"),
    ("VIETINBANK", "Vietin"),
    ("NGAN HANG TMCP CONG THUONG", "Vietin"),
    ("CONG THUONG VIET NAM", "Vietin"),
    ("DAU TU VA PHAT TRIEN", "BIDV"),
    ("BIDV", "BIDV"),
    ("NGOAI THUONG", "VCB"),
    ("VIETCOMBANK", "VCB"),
    ("AGRIBANK", "Agribank"),
    ("NONG NGHIEP VA PHAT TRIEN NONG THON", "Agribank"),
    ("NGAN HANG QUAN DOI", "MB"),
    ("MBBANK", "MB"),
    ("TECHCOMBANK", "TCB"),
    ("KY THUONG", "TCB"),
    ("NGAN HANG A CHAU", "ACB"),
    ("TIEN PHONG", "TPB"),
    ("TPBANK", "TPB"),
    ("SAI GON HA NOI", "SHB"),
    ("TU VAN GIAM SAT", "TVGS"),
    ("TVGS", "TVGS"),
    ("TU VAN THIET KE", "TVTK"),
    ("TVTK", "TVTK"),
    ("TU VAN THAM TRA", "TVTT"),
    ("TVTT", "TVTT"),
    ("UY BAN NHAN DAN", "UBND"),
    ("UBND", "UBND"),
    ("BO XAY DUNG", "BXD"),
    ("BO GIAO THONG VAN TAI", "BGTVT"),
    ("CUC DUONG SAT", "CDS"),
    ("KHO BAC NHA NUOC", "KBNN"),
    ("NGAN HANG", "NH"),
)

_ORG_PREFIX_STRIP_RE = re.compile(
    r"^(?:"
    r"BEN\s+[AB]\s*(?:\([^\)]*\))?\s*[:\-]?\s*|"
    r"NHA\s+THAU\s*(?:THI\s+CONG|CUNG\s+CAP|TU\s+VAN)?\s*[:\-]?\s*|"
    r"CONG\s+TY\s+CO\s+PHAN\s+TAP\s+DOAN\s+|"
    r"CONG\s+TY\s+CO\s+PHAN\s+|CONG\s+TY\s+CP\s+|CTY\s+CP\s+|CTCP\s+|"
    r"CONG\s+TY\s+TRACH\s+NHIEM\s+HUU\s+HAN\s+MOT\s+THANH\s+VIEN\s+|"
    r"CONG\s+TY\s+TRACH\s+NHIEM\s+HUU\s+HAN\s+|"
    r"CONG\s+TY\s+TNHH\s+MOT\s+THANH\s+VIEN\s+|"
    r"CONG\s+TY\s+TNHH\s+MTV\s+|CONG\s+TY\s+TNHH\s+|CTY\s+TNHH\s+|"
    r"TONG\s+CONG\s+TY\s+|TAP\s+DOAN\s+|LIEN\s+DANH\s+|CONG\s+TY\s+"
    r")+",
    re.IGNORECASE,
)
_ORG_FILLER_LEAD_RE = re.compile(
    r"^(?:DAU\s+TU\s+VA\s+XAY\s+DUNG\s+|XAY\s+DUNG\s+VA\s+THUONG\s+MAI\s+|"
    r"XAY\s+DUNG\s+GIAO\s+THONG\s+|XAY\s+DUNG\s+CONG\s+TRINH\s+|XAY\s+DUNG\s+|"
    r"DAU\s+TU\s+VA\s+|THUONG\s+MAI\s+VA\s+DICH\s+VU\s+|THUONG\s+MAI\s+|"
    r"DICH\s+VU\s+|SAN\s+XUAT\s+|XUAT\s+NHAP\s+KHAU\s+|DAU\s+TU\s+|PHAT\s+TRIEN\s+|"
    r"TU\s+VAN\s+THIET\s+KE\s+|TU\s+VAN\s+GIAM\s+SAT\s+|TU\s+VAN\s+|VAT\s+LIEU\s+)+",
    re.IGNORECASE,
)
_SUMMARY_PARTIES_CLAUSE_RE = re.compile(
    r"\bgi[ữư]a\s+(?P<p1>[^.;\n]+?)\s+v[àa]\s+(?P<p2>[^.;\n]+)",
    re.IGNORECASE,
)
_MINUTES_WITH_PARTY_RE = re.compile(
    r"\b(?:l[àa]m\s+vi[ệe]c|h[ọo]p|trao\s+đ[ổo]i)\s+v[ớo]i\s+(?P<party>[^.,;:\n]+?)(?=\s+(?:v[ềe]\b|t[ạa]i\b|ng[àa]y\b)|$)",
    re.IGNORECASE,
)
_PRESERVE_UPPER_ACRONYMS: frozenset[str] = frozenset(
    {
        "GPMB", "TKKT", "TKBVTC", "TKCS", "BPTC", "HSMT", "HSDT", "HSTK", "BCNCKT", "BCNCTKT", "BCKTKT",
        "BCKS", "BCTT", "BQLDA", "BQLDADS",
        "TVGS", "TVTK", "TVTT", "UBND", "HDND", "BXD", "BGTVT", "BTC", "KBNN", "CDS",
        "CDSVN", "VAT", "BIM", "CAD", "FIDIC", "RAMS", "SLA", "VPB", "BIDV",
        "VCB", "MB", "ACB", "TCB", "SHB", "TPB", "TEDI", "QD", "CV", "BB", "BBLV",
        "BBNT", "BBBG", "BBKT", "BBH", "HD", "PLHD", "PL", "BC", "TB", "GM", "KH",
        "XL", "TV", "NT", "NH", "KM", "BCTC", "TGDA", "CLVH", "VN", "QLCL", "TM", "BT", "BV", "BTD", "DT",
    }
)
_DANGLING_TAIL_WORDS: frozenset[str] = frozenset(
    {
        "cho", "cua", "va", "ve", "tai", "theo", "voi", "cac", "tu", "den",
        "trong", "tren", "duoi", "ngay", "so", "de", "la", "nhu", "bi", "duoc",
    }
)
_DOC_TYPE_REDUNDANT_PREFIX_RE: dict[str, re.Pattern[str]] = {
    "BBLV": re.compile(r"^(?:bien\s+ban\s+lam\s+viec|lam\s+viec|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BBNT": re.compile(r"^(?:bien\s+ban\s+nghiem\s+thu|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BBBG": re.compile(r"^(?:bien\s+ban\s+ban\s+giao|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BBKT": re.compile(r"^(?:bien\s+ban\s+kiem\s+tra|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BBH": re.compile(r"^(?:bien\s+ban\s+hop|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BB": re.compile(r"^(?:bien\s+ban\s+(?:lam\s+viec|nghiem\s+thu|ban\s+giao|kiem\s+tra|hop)|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "QD": re.compile(r"^(?:quyet\s+dinh)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "TTR": re.compile(r"^(?:to\s+trinh)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "TB": re.compile(r"^(?:thong\s+bao)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BC": re.compile(r"^(?:bao\s+cao)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "GM": re.compile(r"^(?:giay\s+moi)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "CV": re.compile(r"^(?:cong\s+van)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "HD": re.compile(r"^(?:hop\s+dong)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "PLHD": re.compile(r"^(?:phu\s+luc\s+hop\s+dong|phu\s+luc)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BCNCKT": re.compile(r"^(?:bao\s+cao\s+nghien\s+cuu\s+kha\s+thi|bcnckt)\s*[:\.\-]?\s*", re.IGNORECASE),
    "BCNCTKT": re.compile(r"^(?:bao\s+cao\s+nghien\s+cuu\s+tien\s+kha\s+thi|bcnctkt)\s*[:\.\-]?\s*", re.IGNORECASE),
    "BCKTKT": re.compile(r"^(?:bao\s+cao\s+kinh\s+te\s*\-?\s*ky\s+thuat|bcktkt)\s*[:\.\-]?\s*", re.IGNORECASE),
    "BCKS": re.compile(r"^(?:bao\s+cao\s+khao\s+sat|bcks)\s*[:\.\-]?\s*", re.IGNORECASE),
    "BCTT": re.compile(r"^(?:bao\s+cao\s+tham\s+tra|bctt)\s*[:\.\-]?\s*", re.IGNORECASE),
}
_PROJECT_TAIL_STRIP_RE = re.compile(
    r"\s+(?:thuoc|cua|tai)\s+du\s+an\b.*$",
    re.IGNORECASE,
)


def _trim_on_word_boundary(text: str, max_len: int) -> str:
    """Shorten `text` to <= `max_len` without slicing inside a word or number token (e.g. `2352` -> `235`)."""
    s = (text or "").strip(" _-.")
    if len(s) <= max_len:
        return s
    cut = s[:max_len]
    # If the very next char is a separator, `cut` already ends cleanly at a word boundary
    if max_len < len(s) and s[max_len] in "_- .":
        return cut.rstrip(" _-.") or cut
    # Walk back to the last separator if it keeps >= 50% of budget
    last_sep = max(cut.rfind("-"), cut.rfind("_"), cut.rfind(" "))
    if last_sep >= max(6, int(max_len * 0.5)):
        trimmed = cut[:last_sep].rstrip(" _-.")
        if trimmed:
            return trimmed
    return cut.rstrip(" _-.") or cut


def _resolve_minutes_code(
    doc_type: str | None,
    summary: str | None,
    fallback_stem: str = "",
) -> str:
    """Resolve specific Minutes code (`BBLV`, `BBNT`, `BBBG`, `BBKT`, `BBH`, or `BB`) to avoid redundant text."""
    up_type = to_matching_upper(doc_type or "")
    if up_type in _DOC_TYPE_CODE_MAP and _DOC_TYPE_CODE_MAP[up_type] != "BB":
        return _DOC_TYPE_CODE_MAP[up_type]
    probe = to_matching_upper(f"{summary or ''} {fallback_stem or ''}")
    if "NGHIEM THU" in probe or "BBNT" in probe:
        return "BBNT"
    if "LAM VIEC" in probe or "BBLV" in probe:
        return "BBLV"
    if "BAN GIAO" in probe or "BBBG" in probe:
        return "BBBG"
    if "KIEM TRA" in probe or "BBKT" in probe:
        return "BBKT"
    if "BIEN BAN HOP" in probe or "HOP GIAO BAN" in probe or "BBH" in probe:
        return "BBH"
    return "BB"


def _shorten_contract_party(raw_party: str) -> str:
    """Turn a stakeholder/company/bank name into a crisp tag (e.g. 'Ban', 'VPB', 'TVGS', 'Alpha', 'MienTrung')."""
    raw = strip_accents(raw_party or "").strip(" .,:;-–—")
    if not raw:
        return ""
    cleaned = re.sub(r"\([^\)]*\)", " ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,:;-–—")
    up = to_matching_upper(cleaned)
    # 1. Brand / standard Ban QLDA stakeholder codes (Ban, VPB, BIDV, TVGS, UBND...)
    for phrase, abbr in _STAKEHOLDER_BRAND_MAP:
        if re.search(rf"(?:^|[^A-Z0-9]){re.escape(phrase)}(?:[^A-Z0-9]|$)", up):
            return abbr
    # 2. Parenthesized uppercase acronym like '(TEDI)' (ignoring generic role labels)
    for m_par in re.finditer(r"\(([A-Za-z0-9\-]{2,12})\)", raw):
        token = m_par.group(1).strip()
        if token.upper() not in ("BENA", "BENB", "MUA", "BAN", "CDT", "NT") and any(
            ch.isupper() for ch in token
        ):
            return token
    stripped = _ORG_PREFIX_STRIP_RE.sub("", up).strip()
    if stripped:
        filler_trimmed = _ORG_FILLER_LEAD_RE.sub("", stripped).strip()
        if len([w for w in re.split(r"[^A-Za-z0-9]+", filler_trimmed) if w]) >= 1:
            stripped = filler_trimmed
    core = stripped or up
    words = [w for w in re.split(r"[^A-Za-z0-9]+", core) if w]
    if not words:
        return ""
    picked = words[:3]
    parts: list[str] = []
    for w in picked:
        if w.upper() in _PRESERVE_UPPER_ACRONYMS:
            parts.append(w.upper())
        else:
            parts.append(w[:1].upper() + w[1:].lower())
    tag = "".join(parts)
    return tag[:16]


def _extract_contract_parties_slug(
    issuer_name: str | None,
    summary: str | None,
    *,
    fallback_stem: str = "",
    max_parties: int = 3,
) -> tuple[str, bool]:
    """Extract compact stakeholder list ('Ban-VPB-MienTrung', 'SongHong-MinhPhat'). Returns `(slug, has_multi)`."""
    raw_parties: list[str] = []
    if issuer_name:
        cleaned_iss = re.sub(r"\s+", " ", issuer_name).strip()
        split_parts = re.split(
            r"\s*(?:[,;]|[-–—&/]|\bv[àa]\b)\s*",
            cleaned_iss,
            flags=re.IGNORECASE,
        )
        split_parts = [p.strip(" .,:;-–—") for p in split_parts if p and p.strip(" .,:;-–—")]
        if len(split_parts) >= 2:
            raw_parties = split_parts[:max_parties]

    if len(raw_parties) < 2 and summary:
        m = _SUMMARY_PARTIES_CLAUSE_RE.search(summary)
        if m:
            p1 = m.group("p1").strip(" .,:;-–—")
            p2 = m.group("p2").strip(" .,:;-–—")
            if p1 and p2:
                raw_parties = [p1, p2]

    if not raw_parties:
        for src_txt in (summary or "", fallback_stem.replace("_", " ")):
            m_with = _MINUTES_WITH_PARTY_RE.search(src_txt)
            if m_with:
                party_txt = m_with.group("party").strip(" .,:;-–—")
                if party_txt:
                    if issuer_name:
                        raw_parties = [issuer_name, party_txt]
                    else:
                        raw_parties = [party_txt]
                    break

    if not raw_parties and issuer_name:
        raw_parties = [issuer_name]

    tags: list[str] = []
    seen_low: set[str] = set()
    for p in raw_parties:
        t = _shorten_contract_party(p)
        if t and t.lower() not in seen_low:
            seen_low.add(t.lower())
            tags.append(t)
        if len(tags) >= max_parties:
            break

    if len(tags) >= 2:
        joined = "-".join(tags)
        return _trim_on_word_boundary(joined, 38), True
    if len(tags) == 1:
        return tags[0][:24], False
    return "", False


def _strip_doc_type_from_contract_number(type_code: str, doc_num_slug: str) -> str:
    """Remove redundant embedded `PLHD`/`HD` segment from contract number when leading type is already printed."""
    if not doc_num_slug:
        return ""
    segs = [s for s in doc_num_slug.split("-") if s]
    tc = type_code.upper()
    drop_set = {tc}
    if tc == "HD":
        drop_set.update({"HDMB", "HDTC", "HDTV", "HDXL", "HDKT"})
    filtered = [s for s in segs if s.upper() not in drop_set]
    return "-".join(filtered) if filtered else doc_num_slug


def _slug_issuer(issuer_name: str | None, *, omit_empty: bool = True) -> str:
    raw = strip_accents(issuer_name or "").strip()
    if not raw:
        return "" if omit_empty else "CoQuan"
    up = to_matching_upper(raw)
    for phrase, abbr in _ISSUER_SHORT_MAP:
        if phrase in up:
            return strip_accents(abbr)
    words = [w for w in re.split(r"[^A-Za-z0-9]+", raw) if w]
    if not words:
        return "" if omit_empty else "CoQuan"
    if len(words) <= 2:
        return "_".join(words)[:24]
    # Compact acronym for long agency names
    acronym = "".join(w[0].upper() for w in words[:8] if w)
    return acronym[:16] or ("" if omit_empty else "CoQuan")


def _normalize_summary_word_casing(words: list[str]) -> list[str]:
    """Convert noisy ALL-CAPS multi-word prose into clean Sentence case while preserving acronyms/codes."""
    alpha_words = [w for w in words if any(ch.isalpha() for ch in w)]
    if len(alpha_words) < 3:
        return words
    alpha_chars = [ch for w in alpha_words for ch in w if ch.isalpha()]
    if len(alpha_chars) < 10:
        return words
    upper_ratio = sum(1 for ch in alpha_chars if ch.isupper()) / len(alpha_chars)
    if upper_ratio < 0.65:
        return words
    normalized: list[str] = []
    for w in words:
        up = w.upper()
        if up in _PRESERVE_UPPER_ACRONYMS or (any(ch.isdigit() for ch in w) and any(ch.isalpha() for ch in w)):
            normalized.append(up)
        else:
            normalized.append(w.lower())
    return normalized


def _slug_summary(
    summary: str | None,
    fallback_stem: str,
    max_words: int = 8,
    *,
    word_separator: str = "-",
    doc_type_code: str | None = None,
) -> str:
    sep = word_separator if word_separator in SUPPORTED_RENAME_SEPARATORS else "-"
    ascii_txt = strip_accents(summary or "").strip()
    ascii_txt = _SUMMARY_LEAD_RE.sub("", ascii_txt).strip()
    if ascii_txt and doc_type_code:
        rx = _DOC_TYPE_REDUNDANT_PREFIX_RE.get(doc_type_code.upper())
        if rx is not None:
            deduped = rx.sub("", ascii_txt).strip()
            if len([w for w in re.split(r"[^A-Za-z0-9]+", deduped) if w]) >= 2:
                ascii_txt = deduped
    if ascii_txt:
        trimmed_filler = _SUMMARY_FILLER_LEAD_RE.sub("", ascii_txt).strip()
        if len([w for w in re.split(r"[^A-Za-z0-9]+", trimmed_filler) if w]) >= 4:
            ascii_txt = trimmed_filler
        trimmed_proj = _PROJECT_TAIL_STRIP_RE.sub("", ascii_txt).strip(" ,;:-")
        if len([w for w in re.split(r"[^A-Za-z0-9]+", trimmed_proj) if w]) >= 3:
            ascii_txt = trimmed_proj
    if not ascii_txt:
        ascii_txt = strip_accents(fallback_stem or "").strip()
    words = [w for w in re.split(r"[^A-Za-z0-9]+", ascii_txt) if w]
    if not words:
        return "Van-ban" if sep == "-" else ("Van ban" if sep == " " else "Van_ban")
    words = _normalize_summary_word_casing(words)
    limit_words = max(3, int(max_words or 8))
    selected = words[:limit_words]
    if selected:
        selected[0] = selected[0][:1].upper() + selected[0][1:]
    joined = sep.join(selected)
    if sep == "_":
        joined = _NON_TOKEN_CHARS_RE.sub("_", joined)
        return _MULTI_UNDERSCORE_RE.sub("_", joined).strip("_") or "Van_ban"
    if sep == " ":
        joined = re.sub(r"[^A-Za-z0-9\- ]+", " ", joined)
        return _MULTI_SPACE_RE.sub(" ", joined).strip(" -_") or "Van ban"
    joined = re.sub(r"[^A-Za-z0-9\-]+", "-", joined)
    return _MULTI_DASH_RE.sub("-", joined).strip("-") or "Van-ban"


def _parse_iso_date_obj(issue_date: str | None) -> date | None:
    raw = (issue_date or "").strip()[:10]
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _slug_issue_date(
    issue_date: str | None,
    *,
    date_format: str = RENAME_DATE_FMT_YYMMDD,
    omit_empty: bool = True,
) -> str:
    fmt = (date_format or RENAME_DATE_FMT_YYMMDD).strip().upper()
    if fmt not in SUPPORTED_RENAME_DATE_FORMATS:
        fmt = RENAME_DATE_FMT_YYMMDD
    parsed = _parse_iso_date_obj(issue_date)
    if parsed is not None:
        if fmt == RENAME_DATE_FMT_YYMMDD:
            return parsed.strftime("%y%m%d")
        if fmt == RENAME_DATE_FMT_YYYYMMDD:
            return parsed.strftime("%Y%m%d")
        if fmt == RENAME_DATE_FMT_DOT:
            return parsed.strftime("%y.%m.%d")
        return parsed.isoformat()
    if omit_empty:
        return ""
    if fmt == RENAME_DATE_FMT_YYMMDD:
        return "000000"
    if fmt == RENAME_DATE_FMT_YYYYMMDD:
        return "00000000"
    if fmt == RENAME_DATE_FMT_DOT:
        return "00.00.00"
    return "0000-00-00"


def sanitize_target_filename(filename: str, *, fallback_ext: str = ".pdf") -> str:
    """Sanitize a user-edited target filename for Windows safety and preserve extension."""
    cleaned = Path(filename.strip()).name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", cleaned).strip(" .")
    if not cleaned:
        cleaned = f"Van_ban{fallback_ext}"
    if not Path(cleaned).suffix:
        cleaned = f"{cleaned}{fallback_ext}"
    return cleaned


# Classic Windows MAX_PATH is 260 chars (incl. drive + NUL). Keep generated full paths <= 250 so
# Explorer, Office, Adobe Reader, Zalo, backup tools... can still open the renamed files.
MAX_SAFE_FULL_PATH = 250
_SUFFIX_RESERVE = 4  # room for `_1` .. `_99` anti-collision suffixes


def fit_filename_to_path_limit(
    dest_dir: Path | str,
    filename: str,
    *,
    limit: int = MAX_SAFE_FULL_PATH,
) -> str:
    """Shorten `filename` (keeping its extension) so `dest_dir/filename` stays within `limit` chars.

    Returns the name unchanged when it already fits, or when the folder path itself is so deep that
    fewer than 12 characters would remain (the caller then reports a clear 'path too long' error).
    """
    dir_len = len(str(dest_dir).rstrip("\\/")) + 1
    if dir_len + len(filename) + _SUFFIX_RESERVE <= limit:
        return filename
    ext = Path(filename).suffix
    stem = filename[: len(filename) - len(ext)] if ext else filename
    avail = limit - dir_len - len(ext) - _SUFFIX_RESERVE
    if avail < 12:
        return filename
    trimmed = _trim_on_word_boundary(stem, avail)
    return f"{trimmed}{ext}"


def _is_path_too_long_error(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and getattr(exc, "winerror", None) in (3, 206)


def _path_too_long_message(dest_dir: Path) -> str:
    return (
        f"Đường dẫn quá dài so với giới hạn 260 ký tự của Windows (thư mục dài {len(str(dest_dir))} ký tự). "
        "Hãy rút ngắn tên thư mục chứa hoặc chọn Chế độ 2/3 với thư mục đích ngắn hơn."
    )


def _cleanup_rendered_stem(stem: str) -> str:
    """Collapse duplicate adjacent separators left behind when optional placeholders are empty."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem)
    cleaned = re.sub(r"_+", "_", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"[_ ]+-[_ ]+|_-\s*|\s*-_", "_", cleaned)
    cleaned = re.sub(r"_\s+|\s+_", "_", cleaned)
    cleaned = cleaned.strip(" _-.")
    return cleaned or "Van_ban"


def build_standardized_filename(
    original_name: str | Path,
    *,
    issue_date: str | None = None,
    doc_type: str | None = None,
    doc_number: str | None = None,
    issuer_name: str | None = None,
    summary: str | None = None,
    tokens: Sequence[str] | None = None,
    max_summary_words: int | None = None,
    max_name_length: int | None = None,
    date_format: str | None = None,
    field_separator: str | None = None,
    summary_separator: str | None = None,
    dedupe_doc_type: bool | None = None,
    omit_empty_placeholders: bool | None = None,
    custom_template: str | None = None,
    rename_config: AutoRenameConfig | None = None,
) -> str:
    """Build compact Option A or personally customized filename from metadata + AutoRenameConfig.

    Option A defaults:
    - Date format: `YYMMDD` (6 chars, e.g. `260722`)
    - Field separator: `_`, summary word joiner: `-`, max summary words: `8`
    - Deduplicate `doc_type` when embedded in `doc_number` (e.g. `125-QD-UBND` drops leading `QD_`)
    - Omit empty placeholders (`000000` / `KhongSo`) automatically
    - Supports full personal `custom_template` using `{date}`, `{doc_type}`, `{doc_number}`,
      `{issuer}`, `{summary}`, `{yyyy}`, `{yy}`, `{mm}`, `{dd}` (and Vietnamese aliases `{ngay}`,
      `{loai}`, `{so}`, `{co_quan}`, `{trich_yeu}`).
    """
    orig_path = Path(str(original_name))
    ext = orig_path.suffix.lower() or ".pdf"

    eff_tokens = (
        tokens
        if tokens is not None
        else (rename_config.tokens if rename_config is not None else DEFAULT_RENAME_TOKENS)
    )
    active_tokens = [t for t in eff_tokens if t in ALL_RENAME_TOKENS] or list(DEFAULT_RENAME_TOKENS)

    eff_date_fmt = (
        date_format
        if date_format is not None
        else (rename_config.date_format if rename_config is not None else RENAME_DATE_FMT_YYMMDD)
    )
    eff_field_sep = (
        field_separator
        if field_separator is not None
        else (rename_config.field_separator if rename_config is not None else "_")
    )
    if eff_field_sep not in SUPPORTED_RENAME_SEPARATORS:
        eff_field_sep = "_"

    eff_summary_sep = (
        summary_separator
        if summary_separator is not None
        else (rename_config.summary_separator if rename_config is not None else "-")
    )
    if eff_summary_sep not in SUPPORTED_RENAME_SEPARATORS:
        eff_summary_sep = "-"

    eff_max_words = (
        max_summary_words
        if max_summary_words is not None
        else (rename_config.max_summary_words if rename_config is not None else 8)
    )
    eff_max_len = (
        max_name_length
        if max_name_length is not None
        else (rename_config.max_name_length if rename_config is not None else 120)
    )
    eff_dedupe = (
        dedupe_doc_type
        if dedupe_doc_type is not None
        else (rename_config.dedupe_doc_type if rename_config is not None else True)
    )
    eff_omit_empty = (
        omit_empty_placeholders
        if omit_empty_placeholders is not None
        else (rename_config.omit_empty_placeholders if rename_config is not None else True)
    )
    eff_template = (
        custom_template
        if custom_template is not None
        else (rename_config.custom_template if rename_config is not None else "")
    ).strip()

    date_slug = _slug_issue_date(
        issue_date, date_format=eff_date_fmt, omit_empty=eff_omit_empty
    )
    up_doc_type = to_matching_upper(doc_type or "")
    doc_type_slug = _slug_doc_type(doc_type)
    stem_fallback = _strip_standard_prefix(orig_path.stem, doc_type_code=doc_type_slug)
    if up_doc_type in _MINUTES_DOC_TYPE_UPPERS:
        doc_type_slug = _resolve_minutes_code(doc_type, summary, stem_fallback)
        stem_fallback = _strip_standard_prefix(orig_path.stem, doc_type_code=doc_type_slug)
    doc_num_slug = _slug_doc_number(doc_number, omit_empty=eff_omit_empty)
    issuer_slug = _slug_issuer(issuer_name, omit_empty=eff_omit_empty)
    summary_slug = _slug_summary(
        summary,
        stem_fallback,
        max_words=eff_max_words,
        word_separator=eff_summary_sep,
        doc_type_code=doc_type_slug,
    )

    # Anti-duplication: omit doc_type if doc_number already embeds the exact type code (e.g. 125-QD-UBND)
    if eff_dedupe and doc_num_slug and _doc_number_contains_type_code(doc_type_slug, doc_num_slug):
        doc_type_slug = ""

    cap = max(45, int(eff_max_len or 120))

    # Smart Minutes (BBLV / BBNT / BBBG / BBKT / BBH / BB) naming when using default tokens:
    # Include date + specific code (BBLV/BBNT/...) + concise stakeholders (Ban-VPB-MienTrung, Ban-TVGS-Alpha) + topic (no redundant "Bien-ban-lam-viec").
    if not eff_template and up_doc_type in _MINUTES_DOC_TYPE_UPPERS:
        parties_slug, has_multi_parties = _extract_contract_parties_slug(
            issuer_name,
            summary,
            fallback_stem=stem_fallback,
            max_parties=3,
        )
        # Preserve explicit [Cơ quan] token behavior (e.g. BQLDADS) when caller explicitly chose [Cơ quan] for a single agency
        if not (RENAME_TOKEN_ISSUER in active_tokens and not has_multi_parties):
            clean_min_sum = summary or ""
            if parties_slug and clean_min_sum:
                trimmed_min = _SUMMARY_PARTIES_CLAUSE_RE.sub("", clean_min_sum).strip(" ,;:-–—.")
                trimmed_min = _MINUTES_WITH_PARTY_RE.sub("", trimmed_min).strip(" ,;:-–—.")
                if len([w for w in re.split(r"[^A-Za-z0-9]+", strip_accents(trimmed_min)) if w]) >= 2:
                    clean_min_sum = trimmed_min
            min_summary_slug = _slug_summary(
                clean_min_sum,
                stem_fallback,
                max_words=eff_max_words,
                word_separator=eff_summary_sep,
                doc_type_code=doc_type_slug or "BB",
            )
            fixed_parts = [p for p in (date_slug, doc_type_slug, doc_num_slug, parties_slug) if p]
            if min_summary_slug:
                fixed_len = sum(len(p) for p in fixed_parts) + len(fixed_parts) + len(ext)
                avail_summary = max(12, cap - fixed_len)
                if len(min_summary_slug) > avail_summary:
                    min_summary_slug = _trim_on_word_boundary(min_summary_slug, avail_summary) or "BB"
                fixed_parts.append(min_summary_slug)
            joined = eff_field_sep.join(fixed_parts) if fixed_parts else (doc_type_slug or "BB")
            if len(joined) + len(ext) > cap:
                joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
            candidate = f"{joined}{ext}"
            return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)

    # Smart Contract / Addendum (PLHĐ / HĐ) naming when using default tokens (no custom template):
    # Omit date prefix and highlight `PLHD` / `HD` + number + concise stakeholders + clean subject ("về việc gì").
    if not eff_template and up_doc_type in _CONTRACT_DOC_TYPE_UPPERS:
        parties_slug, has_two_parties = _extract_contract_parties_slug(
            issuer_name,
            summary,
            fallback_stem=stem_fallback,
            max_parties=3,
        )
        use_contract_layout = (
            up_doc_type == "PHU LUC HOP DONG"
            or has_two_parties
            or not date_slug
        )
        if use_contract_layout:
            lead_code = "PLHD" if up_doc_type == "PHU LUC HOP DONG" else "HD"
            clean_num = _strip_doc_type_from_contract_number(lead_code, doc_num_slug)
            clean_sum_src = summary or ""
            if parties_slug and clean_sum_src:
                # Strip verbose "giữa Công ty A và Công ty B" from summary so parties aren't duplicated
                trimmed_sum = _SUMMARY_PARTIES_CLAUSE_RE.sub("", clean_sum_src).strip(" ,;:-–—.")
                # Also strip trailing "ký ngày DD tháng MM năm YYYY" inside referenced parent contract phrase
                trimmed_sum = re.sub(
                    r"\s+k[ýy]\s+ng[àa]y\s+\d{1,2}.*$",
                    "",
                    trimmed_sum,
                    flags=re.IGNORECASE,
                ).strip(" ,;:-–—.")
                if len(trimmed_sum) >= 10:
                    clean_sum_src = trimmed_sum
            contract_summary_slug = _slug_summary(
                clean_sum_src,
                stem_fallback,
                max_words=eff_max_words,
                word_separator=eff_summary_sep,
                doc_type_code=lead_code,
            )
            fixed_parts = [p for p in (lead_code, clean_num, parties_slug) if p]
            if contract_summary_slug:
                fixed_len = sum(len(p) for p in fixed_parts) + len(fixed_parts) + len(ext)
                avail_summary = max(12, cap - fixed_len)
                if len(contract_summary_slug) > avail_summary:
                    contract_summary_slug = _trim_on_word_boundary(
                        contract_summary_slug, avail_summary
                    ) or "HD"
                fixed_parts.append(contract_summary_slug)
            joined = eff_field_sep.join(fixed_parts) if fixed_parts else lead_code
            if len(joined) + len(ext) > cap:
                joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
            candidate = f"{joined}{ext}"
            return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)

    if eff_template:
        parsed_dt = _parse_iso_date_obj(issue_date)
        yyyy = parsed_dt.strftime("%Y") if parsed_dt else ("" if eff_omit_empty else "0000")
        yy = parsed_dt.strftime("%y") if parsed_dt else ("" if eff_omit_empty else "00")
        mm = parsed_dt.strftime("%m") if parsed_dt else ("" if eff_omit_empty else "00")
        dd = parsed_dt.strftime("%d") if parsed_dt else ("" if eff_omit_empty else "00")

        def _render_tpl(sum_val: str) -> str:
            mapping = {
                "date": date_slug,
                "ngay": date_slug,
                "doc_type": doc_type_slug,
                "loai": doc_type_slug,
                "doc_number": doc_num_slug,
                "so": doc_num_slug,
                "issuer": issuer_slug,
                "co_quan": issuer_slug,
                "summary": sum_val,
                "trich_yeu": sum_val,
                "yyyy": yyyy,
                "yy": yy,
                "mm": mm,
                "dd": dd,
            }
            rendered = _TEMPLATE_PLACEHOLDER_RE.sub(
                lambda m: mapping.get(m.group(1).lower(), ""),
                eff_template,
            )
            return _cleanup_rendered_stem(rendered)

        stem_candidate = _render_tpl(summary_slug)
        if len(stem_candidate) + len(ext) > cap and summary_slug:
            overflow = len(stem_candidate) + len(ext) - cap
            trimmed_sum = summary_slug[: max(8, len(summary_slug) - overflow)].rstrip(" _-.")
            stem_candidate = _render_tpl(trimmed_sum)
        if len(stem_candidate) + len(ext) > cap:
            stem_candidate = stem_candidate[: max(12, cap - len(ext))].rstrip(" _-.")
        return f"{stem_candidate}{ext}"

    token_values: dict[str, str] = {
        RENAME_TOKEN_DATE: date_slug,
        RENAME_TOKEN_DOC_TYPE: doc_type_slug,
        RENAME_TOKEN_DOC_NUMBER: doc_num_slug,
        RENAME_TOKEN_ISSUER: issuer_slug,
        RENAME_TOKEN_SUMMARY: summary_slug,
    }

    non_summary_parts = [
        token_values[t]
        for t in active_tokens
        if t != RENAME_TOKEN_SUMMARY and token_values.get(t)
    ]
    if RENAME_TOKEN_SUMMARY in active_tokens and token_values.get(RENAME_TOKEN_SUMMARY):
        fixed_len = sum(len(p) for p in non_summary_parts) + len(non_summary_parts) + len(ext)
        avail_summary = max(10, cap - fixed_len)
        s_part = token_values[RENAME_TOKEN_SUMMARY]
        if len(s_part) > avail_summary:
            s_part = _trim_on_word_boundary(s_part, avail_summary) or "VB"
        token_values[RENAME_TOKEN_SUMMARY] = s_part

    parts = [token_values[t] for t in active_tokens if token_values.get(t)]
    joined = eff_field_sep.join(parts) if parts else "Van_ban"
    if len(joined) + len(ext) > cap:
        joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
    candidate = f"{joined}{ext}"
    candidate = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)
    return candidate


def resolve_ban_qlda_archive_subfolder(
    *,
    doc_type: str | None = None,
    document_group: str | None = None,
    summary: str | None = None,
) -> str:
    """Map document metadata to one of the 6 standard Ban QLDA archive folders."""
    grp = to_matching_upper(document_group or "")
    dtype = to_matching_upper(doc_type or "")
    sum_up = to_matching_upper(summary or "")

    # 06_GPMB
    if (
        "GPMB" in grp
        or "GIAI PHONG MAT BANG" in sum_up
        or "BOI THUONG" in sum_up
        or "TAI DINH CU" in sum_up
    ):
        return "06_GPMB"

    # 05_Thanh_quyet_toan
    if (
        "TAI CHINH" in grp
        or "THANH TOAN" in grp
        or "QUYET TOAN" in grp
        or "THANH TOAN" in sum_up
        or "QUYET TOAN" in sum_up
        or "TAM UNG" in sum_up
        or "GIAI NGAN" in sum_up
    ):
        return "05_Thanh_quyet_toan"

    # 03_Dau_thau_Hop_dong
    if (
        "DAU THAU" in grp
        or "HOP DONG" in grp
        or dtype in ("HOP DONG", "PHU LUC HOP DONG", "HO SO MOI THAU", "HO SO DU THAU", "CONTRACT")
        or "LUA CHON NHA THAU" in sum_up
        or "HSMT" in sum_up
        or "HSDT" in sum_up
    ):
        return "03_Dau_thau_Hop_dong"

    # 04_Thi_cong_QLCL
    if (
        "THI CONG" in grp
        or "CHAT LUONG" in grp
        or "NGHIEM THU" in grp
        or "AN TOAN" in grp
        or "RAMS" in grp
        or dtype in ("BIEN BAN NGHIEM THU", "CHUNG CHI / CO-CQ")
        or "NGHIEM THU" in sum_up
        or "CO-CQ" in sum_up
    ):
        return "04_Thi_cong_QLCL"

    # 02_Thiet_ke_Du_toan
    if (
        "KHAO SAT" in grp
        or "THIET KE" in grp
        or "THAM TRA" in grp
        or "THAM DINH" in grp
        or dtype in (
            "BAN VE",
            "CHI DAN KY THUAT",
            "DU TOAN / BANG GIA",
            "BAO CAO KHAO SAT",
            "BAO CAO THAM TRA",
        )
        or "THIET KE" in sum_up
        or "DU TOAN" in sum_up
        or "KHAO SAT" in sum_up
    ):
        return "02_Thiet_ke_Du_toan"

    # 01_Phap_ly (default for Quyết định, Pháp lý, Quản lý dự án, Công văn chung)
    return BAN_QLDA_ARCHIVE_FOLDERS[0]


def _same_path_or_file(path_a: Path, path_b: Path) -> bool:
    if os.path.normcase(os.path.abspath(str(path_a))) == os.path.normcase(
        os.path.abspath(str(path_b))
    ):
        return True
    try:
        if path_a.exists() and path_b.exists():
            return os.path.samefile(str(path_a), str(path_b))
    except OSError:
        pass
    return False


def _files_have_identical_content(path_a: Path, path_b: Path) -> bool:
    try:
        if not (path_a.is_file() and path_b.is_file()):
            return False
        if path_a.stat().st_size != path_b.stat().st_size:
            return False
        ha = hashlib.sha256()
        hb = hashlib.sha256()
        with path_a.open("rb") as fa, path_b.open("rb") as fb:
            while True:
                ca = fa.read(65536)
                cb = fb.read(65536)
                if not ca and not cb:
                    break
                if ca != cb:
                    return False
                ha.update(ca)
                hb.update(cb)
        return ha.digest() == hb.digest()
    except OSError:
        return False


def _unique_destination(
    dest_dir: Path,
    desired_name: str,
    source_path: Path,
    *,
    allow_numeric_suffix: bool = True,
) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    cand = dest_dir / desired_name
    if _same_path_or_file(cand, source_path):
        return source_path
    if not cand.exists():
        return cand
    if not allow_numeric_suffix or _files_have_identical_content(cand, source_path):
        return source_path
    stem = Path(desired_name).stem
    ext = Path(desired_name).suffix
    idx = 1
    while True:
        alt = dest_dir / f"{stem}_{idx}{ext}"
        if _same_path_or_file(alt, source_path):
            return source_path
        if not alt.exists():
            return alt
        idx += 1


@dataclass(slots=True)
class FileOperationPlanItem:
    """Single user-editable rename/archive plan row."""

    doc_id: int
    source_path: Path
    target_filename: str
    archive_subfolder: str = "01_Phap_ly"
    selected: bool = True


@dataclass(slots=True)
class FileOperationOutcome:
    """Result for one executed rename/copy/archive operation."""

    doc_id: int
    source_path: Path
    dest_path: Path | None
    action: str  # "RENAMED" | "COPIED" | "MOVED" | "SKIPPED" | "ERROR"
    message: str = ""
    db_path_changed: bool = False


def execute_file_operation(
    item: FileOperationPlanItem,
    *,
    save_mode: str = SAVE_MODE_IN_PLACE,
    target_root: Path | None = None,
    archive_action: str = "COPY",
) -> FileOperationOutcome:
    """Execute one file rename, copy-to-folder, or Ban QLDA archive filing operation safely."""
    src = Path(item.source_path)
    if not src.is_file():
        return FileOperationOutcome(
            doc_id=item.doc_id,
            source_path=src,
            dest_path=None,
            action="ERROR",
            message=f"Không tìm thấy tệp gốc: {src}",
        )

    safe_name = sanitize_target_filename(item.target_filename, fallback_ext=src.suffix.lower() or ".pdf")
    mode = (save_mode or SAVE_MODE_IN_PLACE).strip().upper()
    act = (archive_action or "COPY").strip().upper()

    try:
        return _execute_file_operation_inner(
            item, src, safe_name, mode, act, target_root
        )
    except OSError as exc:
        if _is_path_too_long_error(exc):
            return FileOperationOutcome(
                doc_id=item.doc_id,
                source_path=src,
                dest_path=None,
                action="ERROR",
                message=_path_too_long_message(src.parent if mode == SAVE_MODE_IN_PLACE else Path(target_root or src.parent)),
            )
        raise


def _execute_file_operation_inner(
    item: FileOperationPlanItem,
    src: Path,
    safe_name: str,
    mode: str,
    act: str,
    target_root: Path | None,
) -> FileOperationOutcome:
    if mode == SAVE_MODE_IN_PLACE:
        dest_dir = src.parent
        safe_name = fit_filename_to_path_limit(dest_dir, safe_name)
        dest_path = _unique_destination(dest_dir, safe_name, src)
        if _same_path_or_file(dest_path, src):
            return FileOperationOutcome(
                doc_id=item.doc_id,
                source_path=src,
                dest_path=src,
                action="SKIPPED",
                message="Tên tệp không đổi hoặc đã tồn tại bản trùng nội dung.",
            )
        shutil.move(str(src), str(dest_path))
        return FileOperationOutcome(
            doc_id=item.doc_id,
            source_path=src,
            dest_path=dest_path,
            action="RENAMED",
            message=f"{src.name} -> {dest_path.name}",
            db_path_changed=True,
        )

    if target_root is None:
        return FileOperationOutcome(
            doc_id=item.doc_id,
            source_path=src,
            dest_path=None,
            action="ERROR",
            message="Vui lòng chọn thư mục đích cho chế độ sao chép / lưu trữ.",
        )

    if mode == SAVE_MODE_COPY_TO_FOLDER:
        dest_dir = Path(target_root)
        safe_name = fit_filename_to_path_limit(dest_dir, safe_name)
        dest_path = _unique_destination(dest_dir, safe_name, src)
        if _same_path_or_file(dest_path, src):
            return FileOperationOutcome(
                doc_id=item.doc_id,
                source_path=src,
                dest_path=src,
                action="SKIPPED",
                message="Tệp đích trùng tệp nguồn.",
            )
        shutil.copy2(str(src), str(dest_path))
        return FileOperationOutcome(
            doc_id=item.doc_id,
            source_path=src,
            dest_path=dest_path,
            action="COPIED",
            message=f"Đã sao chép tới {dest_path}",
            db_path_changed=False,
        )

    if mode == SAVE_MODE_ARCHIVE_BAN_QLDA:
        sub = item.archive_subfolder.strip() or BAN_QLDA_ARCHIVE_FOLDERS[0]
        dest_dir = Path(target_root) / sub
        safe_name = fit_filename_to_path_limit(dest_dir, safe_name)
        dest_path = _unique_destination(dest_dir, safe_name, src)
        if _same_path_or_file(dest_path, src):
            return FileOperationOutcome(
                doc_id=item.doc_id,
                source_path=src,
                dest_path=src,
                action="SKIPPED",
                message="Tệp đã nằm sẵn trong thư mục lưu trữ đích.",
            )
        if act == "MOVE":
            shutil.move(str(src), str(dest_path))
            return FileOperationOutcome(
                doc_id=item.doc_id,
                source_path=src,
                dest_path=dest_path,
                action="MOVED",
                message=f"Đã di chuyển vào {sub}/{dest_path.name}",
                db_path_changed=True,
            )
        shutil.copy2(str(src), str(dest_path))
        return FileOperationOutcome(
            doc_id=item.doc_id,
            source_path=src,
            dest_path=dest_path,
            action="COPIED",
            message=f"Đã sao chép vào {sub}/{dest_path.name}",
            db_path_changed=False,
        )

    return FileOperationOutcome(
        doc_id=item.doc_id,
        source_path=src,
        dest_path=None,
        action="ERROR",
        message=f"Chế độ lưu không hợp lệ: {mode}",
    )


def rename_or_move_document(
    source_path: Path,
    result: ExtractionResult,
    *,
    rename_config: AutoRenameConfig | None = None,
    target_dir: Path | None = None,
    force_rename: bool = False,
) -> Path:
    """Move and/or rename `source_path` safely without overwriting or duplicating `_1`, `_2`.

    - When `rename_config.allows_auto()` is False (default) and `force_rename` is False,
      the original filename is strictly preserved.
    - Anti-duplication: If `source_path.name` already matches `[YYYY-MM-DD]_[LoaiVB]_[SoVB]_...`,
      it is NEVER renamed again and NEVER receives `_1`, `_2` suffixes.
    """
    cfg = rename_config or AutoRenameConfig()
    src = Path(source_path)
    dest_folder = Path(target_dir) if target_dir is not None else src.parent
    same_folder = os.path.normcase(os.path.abspath(str(dest_folder))) == os.path.normcase(
        os.path.abspath(str(src.parent))
    )

    already_standard = is_standardized_filename(src.name)
    should_rename = force_rename or cfg.allows_auto()

    if already_standard:
        if same_folder:
            return src
        desired_name = src.name
        dest_cand = dest_folder / desired_name
        dest_folder.mkdir(parents=True, exist_ok=True)
        if _same_path_or_file(dest_cand, src):
            return src
        if dest_cand.exists():
            # Never append _1, _2 onto an already-standardized file
            return src
        shutil.move(str(src), str(dest_cand))
        return dest_cand

    if should_rename:
        desired_name = build_standardized_filename(
            src.name,
            issue_date=result.issue_date,
            doc_type=result.doc_type,
            doc_number=result.doc_number,
            issuer_name=result.issuer_name,
            summary=result.summary,
            rename_config=cfg,
        )
    else:
        desired_name = src.name

    desired_name = fit_filename_to_path_limit(dest_folder, desired_name)
    dest_path = _unique_destination(dest_folder, desired_name, src)
    if _same_path_or_file(dest_path, src):
        return src

    shutil.move(str(src), str(dest_path))
    return dest_path
