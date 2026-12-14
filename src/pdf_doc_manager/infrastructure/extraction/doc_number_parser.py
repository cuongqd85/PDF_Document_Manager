"""Structured extractor for Vietnamese administrative document number and symbol (Số, ký hiệu văn bản)."""

from __future__ import annotations

from datetime import date
import re

from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import ExtractionMethod, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import FieldTrace
from pdf_doc_manager.infrastructure.extraction.layout_zones import (
    DocumentLayout,
    LineSpan,
    is_incoming_stamp_line,
    is_signature_metadata_line,
)

# OCR confusable digit pairs commonly misread in scanned/stamped document numbers
CONFUSABLE_DIGIT_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {
        ("1", "7"),
        ("7", "1"),
        ("2", "9"),
        ("9", "2"),
        ("3", "8"),
        ("8", "3"),
        ("0", "6"),
        ("6", "0"),
        ("5", "8"),
        ("8", "5"),
    }
)

# Labeled form: "Số: 8291/UBND-KTN", "SỐ 125/QĐ-UBND", "Số văn bản: 068/2026/SIYUANLAOHEHAIYAN"
_DOC_NUM_LABELED_RE = re.compile(
    r"(?:^|\b)(?:S[ốoóồộỗổ]|S[ÔO]|5[ốo]|S6)(?:\s*(?:v[ăa]n\s*b[ảa]n|VB|hi[ệe]u|/\s*K[ýy]\s*hi[ệe]u))?\s*[:\.\-_\s]{0,15}"
    r"([0-9]{1,6}(?:[\s\._]{0,6}/[\s\._]{0,6}[0-9]{4})?[\s\._]{0,10}/\s*[A-ZĐa-zđ0-9\.]{2,32}(?:\s*-\s*[A-ZĐa-zđ0-9\.]{1,15}){0,3})",
    re.IGNORECASE,
)
_LABEL_ONLY_RE = re.compile(
    r"^(?:S[ốoóồộỗổ]|S[ÔO]|5[ốo]|S6)(?:\s*(?:v[ăa]n\s*b[ảa]n|VB|hi[ệe]u|/\s*K[ýy]\s*hi[ệe]u))?\s*[:\.\-]?\s*$",
    re.IGNORECASE,
)
# Chinese official red-header document number fallback: "四院老河海研〔2026〕068号"
_CN_DOC_NUM_RE = re.compile(
    r"([\u4e00-\u9fff]{2,14}\s*[〔\[\(（]\s*(?:19|20)\d{2}\s*[〕\]\)）]\s*\d{1,6}\s*号)"
)

# Technical Standards & Norms (Vietnamese TCVN/QCVN/TCXD/TCCS/TCN, Chinese TB/GB/Q-CR/JTG/CJJ/DL/SL/JGJ, International ISO/IEC/EN/UIC/ASTM/DIN/JIS)
# Supports ASCII hyphen (-), Unicode en/em-dash (–/—), minus (−), colon (:), or space before a 4-digit year (e.g. "TB 10002—2017", "TB 10035 2018").
# Carefully excludes Vietnamese "Thông báo" numbers like "125/TB-UBND" or "TB 125-BQLDA" by requiring 4-6 digits + 4-digit year for bare TB/GB.
_STD_DASH = r"[\-\u2010-\u2015\u2212]"
_STD_YR_SEP = r"(?:[:\-\u2010-\u2015\u2212]|\s+)"
_STANDARD_CODE_RE = re.compile(
    rf"(?<![A-Za-z0-9])("
    rf"(?P<vn_std>TCVN|QCVN|TCXDVN|TCXD|TCCS)\s*(?:{_STD_DASH}|_)?\s*(?P<vn_num>\d{{1,6}}(?:[\.\-\u2010-\u2015\u2212]\d{{1,3}}){{0,2}}(?:{_STD_YR_SEP}(?:19|20)\d{{2}}|[:\-\u2010-\u2015\u2212]\d{{2}})?(?:[/\-][A-ZĐ]{{2,12}})?)"
    rf"|(?P<tcn_pfx>\d{{2}}\s*TCN)\s*(?:{_STD_DASH}|_)?\s*(?P<tcn_num>\d{{1,5}}(?:[\.\-\u2010-\u2015\u2212]\d{{1,3}}){{0,2}}(?:{_STD_YR_SEP}(?:19|20)\d{{2}}|[:\-\u2010-\u2015\u2212]\d{{2}})?)"
    rf"|(?P<cn_rec>(?:TB|GB|JTG|CJJ|DL|SL|JGJ|YB|HG|SY|QC|JT|DB\d{{2}}|SH|NB|YD|GA|AQ|NY|HJ)[/\-]T|Q[/\-]CR|TJ[/\-]GW)\s*(?:{_STD_DASH}|_)?\s*(?P<cn_rec_num>[A-Z]?\d{{1,6}}(?:[\.\-\u2010-\u2015\u2212]\d{{1,3}}){{0,2}}(?:{_STD_YR_SEP}(?:19|20)\d{{2}}|[:\-\u2010-\u2015\u2212]\d{{2}}))"
    rf"|(?P<cn_mand>TB|GB)\s*(?:{_STD_DASH}|_)?\s*(?P<cn_mand_num>\d{{4,6}}(?:\.\d{{1,2}})?{_STD_YR_SEP}(?:19|20)\d{{2}})"
    rf"|(?P<cn_ind>JTG|JTJ|CJJ|JGJ|CECS|TZ|SL)\s*(?:{_STD_DASH}|_)?\s*(?P<cn_ind_num>[A-Z]?\d{{1,5}}(?:[\.\-\u2010-\u2015\u2212]\d{{1,3}}){{0,2}}(?:{_STD_YR_SEP}(?:19|20)\d{{2}}|[:\-\u2010-\u2015\u2212]\d{{2}}))"
    rf"|(?P<intl_pfx>ISO(?:/IEC)?|IEC|BS\s+EN|EN|DIN|JIS)\s+(?P<intl_num>[A-Z]?\d{{2,6}}(?:[\.\-\u2010-\u2015\u2212]\d{{1,3}}){{0,2}}(?:{_STD_YR_SEP}(?:19|20)\d{{2}})?)"
    rf"|(?P<uic_pfx>UIC)\s+(?P<uic_num>\d{{3,4}}(?:{_STD_DASH}\d{{1,2}})?R?)"
    rf"|(?P<astm_pfx>ASTM)\s+(?P<astm_num>[A-Z]\d{{1,4}}(?:/[A-Z]\d{{1,4}}M?)?(?:{_STD_DASH}\d{{2,4}})?)"
    rf")(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_SECONDARY_STD_REF_TAIL_RE = re.compile(
    rf"^[\s/,;(]+(?:[A-Z]{{1,4}}\s*{_STD_DASH}?\s*\d{{1,6}}(?:[:\-\u2010-\u2015\u2212]\d{{2,4}})?)\)?\s*$",
    re.IGNORECASE,
)


def _format_standard_match(m: re.Match[str]) -> str:
    """Normalize a regex match of `_STANDARD_CODE_RE` into clean canonical form like `TB 10001-2016`."""
    for pfx_key, num_key in (
        ("vn_std", "vn_num"),
        ("tcn_pfx", "tcn_num"),
        ("cn_rec", "cn_rec_num"),
        ("cn_mand", "cn_mand_num"),
        ("cn_ind", "cn_ind_num"),
        ("intl_pfx", "intl_num"),
        ("uic_pfx", "uic_num"),
        ("astm_pfx", "astm_num"),
    ):
        pfx = m.group(pfx_key)
        if pfx:
            num = m.group(num_key) or ""
            clean_pfx = re.sub(r"\s+", " ", pfx.strip()).upper()
            # Normalize Unicode dashes (–, —, −) to ASCII '-' and space before 4-digit year to '-'
            clean_num = re.sub(r"[\u2010-\u2015\u2212]+", "-", num.strip()).upper()
            clean_num = re.sub(r"\s+(?=(?:19|20)\d{2}\b)", "-", clean_num)
            clean_num = re.sub(r"\s+", "", clean_num)
            clean_num = re.sub(r"-{2,}", "-", clean_num)
            return f"{clean_pfx} {clean_num}".strip()
    return re.sub(r"\s+", " ", m.group(1).strip()).upper()


def extract_standard_code(text: str | None) -> str | None:
    """Extract the first technical standard/norm code (e.g. `TB 10001-2016`, `TCVN 11823-2017`, `QCVN 02:2022/BXD`)."""
    raw = (text or "").strip()
    if not raw:
        return None
    m = _STANDARD_CODE_RE.search(raw)
    if not m:
        return None
    return _format_standard_match(m)


def is_standard_code(value: str | None) -> bool:
    """Return True when `value` is a technical standard/norm code (including paired archive refs like `TB 10002—2017 / PJ 460—2017`)."""
    raw = (value or "").strip()
    if not raw:
        return False
    m = _STANDARD_CODE_RE.match(raw)
    if m is None:
        return False
    tail = raw[m.end() :].strip()
    if not tail:
        return True
    return _SECONDARY_STD_REF_TAIL_RE.match(tail) is not None


def format_standard_code_for_filename(code: str | None) -> str:
    """Format a standard code safely for Windows filenames while preserving `PREFIX NUMBER-YEAR` spacing.

    Examples:
      - `TB 10001-2016` -> `TB 10001-2016`
      - `TB/T 3193-2016` -> `TB-T 3193-2016`
      - `Q/CR 9211-2015` -> `Q-CR 9211-2015`
      - `TCVN 11823-1:2017` -> `TCVN 11823-1-2017`
      - `QCVN 02:2022/BXD` -> `QCVN 02-2022-BXD`
    """
    extracted = extract_standard_code(code)
    raw = extracted or (code or "").strip()
    if not raw:
        return ""
    cleaned = raw.replace("/", "-").replace("\\", "-").replace(":", "-")
    cleaned = re.sub(r"[^A-Za-z0-9\-\.\s]+", "-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -.")
    return cleaned[:40]

# English / FIDIC correspondence & contract labels: "Our Ref:", "Ref.:", "Letter No.:", "No.:"
_EN_DOC_NUM_LABELED_RE = re.compile(
    r"(?<!Your\s)(?:^|\b)(?:Our\s+Ref\.?|Ref\.?|Letter\s+No\.?|Contract\s+No\.?|No\.?)\s*[:\-]?\s*"
    r"([A-Z0-9][A-Z0-9\./\-]{2,40})",
    re.IGNORECASE,
)
_EN_LABEL_ONLY_RE = re.compile(
    r"^(?:Our\s+Ref\.?|Ref\.?|Letter\s+No\.?|Contract\s+No\.?|No\.?)\s*[:\-]?\s*$",
    re.IGNORECASE,
)
_EN_REF_CODE_STANDALONE_RE = re.compile(
    r"\b([A-Z0-9]{2,12}(?:\s*[-/]\s*[A-Z0-9\.]{1,14}){1,4})\b"
)

# Typed Decree 30 code without "Số:" label (e.g. "125/QĐ-UBND", "12 / QĐ - UBND")
_DOC_NUM_TYPED_STANDALONE_RE = re.compile(
    r"\b([0-9]{1,6}(?:\s*/\s*[0-9]{4})?\s*/\s*(?:QĐ|QD|NQ|CT|TB|TTr|TT|BC|BB|HD|HĐ|CV|KH|PA|ĐA|DA|GUQ|GM|CĐ|CD)"
    r"\s*-\s*[A-ZĐa-zđ0-9\.]{2,18}(?:\s*-\s*[A-ZĐa-zđ0-9\.]{1,15}){0,2})\b",
    re.IGNORECASE,
)

# General administrative agency code without type prefix (e.g. "8291/UBND-KTN", "12 /BQLDAĐS-DA5")
_DOC_NUM_AGENCY_STANDALONE_RE = re.compile(
    r"\b([0-9]{1,6}(?:\s*/\s*[0-9]{4})?\s*/\s*[A-ZĐ][A-ZĐ0-9]{1,14}(?:\s*-\s*[A-ZĐ0-9\.]{1,15}){1,3})\b"
)

# Bare slash agency code (e.g. "125/UBND" or "068/2026/SIYUANLAOHEHAIYAN")
_DOC_NUM_SIMPLE_STANDALONE_RE = re.compile(
    r"\b([0-9]{1,6}(?:\s*/\s*[0-9]{4})?\s*/\s*[A-ZĐ]{2,32})\b"
)

# Blank/missing placeholder like "Số: ..../QĐ-UBND", "Số:   /BQLDAĐS-DA5", or "/BQLDAĐS-DA5"
_DOC_NUM_BLANK_RE = re.compile(
    r"(?:(?:S[ốoóồộỗổ]|SO|S6)\s*[:\.\-]?\s*)?[\._\-\s]{0,30}/\s*([A-ZĐ][A-ZĐ0-9]{1,14}(?:-[A-ZĐ0-9\.]{1,15})*)",
    re.IGNORECASE,
)
_BARE_DIGITS_LINE_RE = re.compile(r"^\s*(?:S[ốoóồộỗổ]|SO|S6)?\s*[:\.]?\s*(\d{1,5})\s*$", re.IGNORECASE)

_CITED_NUMBER_CONTEXT_RE = re.compile(
    r"(?:CAN CU|THUC HIEN|THEO CONG VAN|TAI CONG VAN|THEO QUYET DINH|TAI QUYET DINH|"
    r"CONG VAN SO|QUYET DINH SO|TO TRINH SO|THONG BAO SO|VAN BAN SO|KEM THEO|"
    r"VE VIEC|V/V|NOI NHAN)",
    re.IGNORECASE,
)

_COMPACT8_DATE_START_RE = re.compile(
    r"^\s*((?:19|20)\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)[\s_\-\./]*(.*)$"
)
_COMPACT6_DATE_START_RE = re.compile(
    r"^\s*(1[0-9]|2[0-9]|3[0-5]|9[0-9])(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)[\s_\-\./]*(.*)$"
)
_MID_GLUED_OR_SEP_NUM_CODE_RE = re.compile(
    r"^(?:[A-ZĐ]{2,12}[\s_\-/]+){0,3}"
    r"(\d{1,5})(?:[\s_\-/]+|(?=[A-ZĐa-zđ]))"
    r"([A-ZĐa-zđ]{2,16}(?:-[A-ZĐa-zđ0-9\.]{1,16}){1,3})\b",
    re.IGNORECASE,
)
_MID_AGENCY_BEFORE_NUM_RE = re.compile(
    r"^(?:[A-ZĐ]{2,10}[\s_\-/]+){0,2}([A-ZĐ]{2,12})[\s_\-/]+(\d{1,5})(?![0-9A-Za-zÀ-ỹ])",
    re.IGNORECASE,
)


def is_compact_date_digits(digits: str | None) -> bool:
    """Return True when `digits` is a valid 6-digit `YYMMDD` or 8-digit `YYYYMMDD` date token."""
    s = (digits or "").strip()
    if len(s) == 8 and s.isdigit():
        m8 = _COMPACT8_DATE_START_RE.match(s)
        if not m8:
            return False
        try:
            date(int(m8.group(1)), int(m8.group(2)), int(m8.group(3)))
            return True
        except ValueError:
            return False
    if len(s) == 6 and s.isdigit():
        m6 = _COMPACT6_DATE_START_RE.match(s)
        if not m6:
            return False
        yy = int(m6.group(1))
        year = (1900 + yy) if yy >= 90 else (2000 + yy)
        try:
            date(year, int(m6.group(2)), int(m6.group(3)))
            return True
        except ValueError:
            return False
    return False


def split_leading_compact_date(text: str | None) -> tuple[str | None, str | None, str]:
    """Split leading 8-digit `YYYYMMDD` or 6-digit `YYMMDD` prefix into `(iso_date, raw_ddmmyyyy, rest)`."""
    raw = (text or "").strip()
    if not raw:
        return None, None, ""
    m8 = _COMPACT8_DATE_START_RE.match(raw)
    if m8:
        y, mo, d, rest = int(m8.group(1)), int(m8.group(2)), int(m8.group(3)), m8.group(4)
        try:
            return date(y, mo, d).isoformat(), f"{d:02d}/{mo:02d}/{y}", rest.strip()
        except ValueError:
            pass
    m6 = _COMPACT6_DATE_START_RE.match(raw)
    if m6:
        yy, mo, d, rest = int(m6.group(1)), int(m6.group(2)), int(m6.group(3)), m6.group(4)
        y = (1900 + yy) if yy >= 90 else (2000 + yy)
        try:
            return date(y, mo, d).isoformat(), f"{d:02d}/{mo:02d}/{y}", rest.strip()
        except ValueError:
            pass
    return None, None, raw


def strip_date_prefix_from_doc_number(raw_number: str | None) -> str:
    """Strip accidental 6/8-digit `YYMMDD`/`YYYYMMDD` prefix glued onto a doc number string."""
    s = (raw_number or "").strip()
    if not s:
        return ""
    # Only inspect strings starting with 6 or 8 digits followed by separator (`-`, `/`, `_`, space)
    m_lead = re.match(r"^(\d{6}|\d{8})(?=[\s_\-/])", s)
    if not m_lead or not is_compact_date_digits(m_lead.group(1)):
        return s

    _, _, rest = split_leading_compact_date(s)
    if not rest:
        return ""
    # 1. Explicit slash doc number inside remainder (e.g. "BDS-1704/BQLDA-DA5" -> "1704/BQLDA-DA5")
    m_slash = re.search(
        r"(\d{1,5}\s*/\s*[A-ZĐa-zđ0-9\.]{2,18}(?:\s*-\s*[A-ZĐa-zđ0-9\.]{1,16}){0,3})",
        rest,
    )
    if m_slash:
        return m_slash.group(1)

    # 2. Glued or hyphenated middle number + code (e.g. "BDS-1704bqlda-da5", "BDS-GM-4476bqlda-vp")
    m_mid = _MID_GLUED_OR_SEP_NUM_CODE_RE.match(rest)
    if m_mid:
        num_part = str(int(m_mid.group(1)))
        code_part = re.sub(r"(?i)[_-]?signed$", "", m_mid.group(2)).upper()
        return f"{num_part}/{code_part}"

    # 3. Agency before number (e.g. "BXD-1900" -> "1900/BXD")
    m_ag = _MID_AGENCY_BEFORE_NUM_RE.match(rest)
    if m_ag:
        agency = m_ag.group(1).upper()
        num_part = str(int(m_ag.group(2)))
        return f"{num_part}/{agency}"

    return ""


def extract_blank_doc_number_suffix(text: str) -> str | None:
    """Return printed doc-number symbol suffix when 'Số:   /SUFFIX' lacks leading digits."""
    if not text:
        return None
    for ln in text.splitlines()[:18]:
        up = ln.strip()
        if not up:
            continue
        # Only detect placeholders where nothing numeric precedes '/'
        m = re.search(
            r"(?:S[ốoóồộỗổ]|SO|S6)\s*[:\.]?\s*[\._\-\s]{0,30}/\s*([A-ZĐ][A-ZĐ0-9\.]{1,15}(?:\s*-\s*[A-ZĐ0-9\.]{1,15})+)",
            up,
            re.IGNORECASE,
        )
        if m:
            before_slash = up[: m.start(1)]
            # Ensure there are no digits between label and '/'
            label_split = re.split(r"[:\.]", before_slash, maxsplit=1)
            gap = label_split[-1] if label_split else before_slash
            if not re.search(r"\d", gap):
                return re.sub(r"\s+", "", m.group(1)).upper()
    return None


def compact_doc_number_separators(raw_number: str) -> str:
    """Remove redundant spaces/dots around '/' and '-' while preserving original casing."""
    stripped = strip_date_prefix_from_doc_number(raw_number)
    cleaned = re.sub(r"[\s\._]*/\s*", "/", (stripped or "").strip())
    cleaned = re.sub(r"\s*-\s*", "-", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def normalize_doc_number(raw_number: str) -> str:
    """Normalize whitespace, uppercase suffix, and common OCR QD->QĐ while preserving raw separately."""
    cleaned = compact_doc_number_separators(raw_number)
    cleaned = re.sub(r"\s+", "", cleaned).upper()

    parts = cleaned.split("/", 1)
    if len(parts) == 2:
        prefix, suffix = parts
        if re.fullmatch(r"[0-9Oo]+", prefix):
            prefix = prefix.replace("O", "0").replace("o", "0")
        suffix = re.sub(r"^QD(?=-|$)", "QĐ", suffix)
        suffix = re.sub(r"^(\d{4}/)QD(?=-|$)", r"\1QĐ", suffix)
        suffix = re.sub(r"^CD(?=-|$)", "CĐ", suffix)
        cleaned = f"{prefix}/{suffix}"
    return cleaned


def is_valid_doc_number_structure(value: str | None) -> tuple[bool, float]:
    """Validate administrative, technical standard, or international FIDIC doc number syntax."""
    if not value:
        return False, 0.0
    if is_standard_code(value):
        return True, 0.95
    raw_lead = re.match(r"^\s*(\d{6}|\d{8})(?=[\s_\-/])", value)
    if raw_lead and is_compact_date_digits(raw_lead.group(1)):
        return False, 0.10
    norm = normalize_doc_number(value)
    if not norm:
        return False, 0.0
    first_tok = re.split(r"[-/]", norm, maxsplit=1)[0]
    if first_tok.isdigit() and is_compact_date_digits(first_tok):
        return False, 0.10
    if re.fullmatch(
        r"\d{1,6}(?:/(?:19|20)\d{2})?/[A-ZĐ0-9]{2,14}-[A-ZĐ0-9\-\.]{1,20}",
        norm,
    ):
        return True, 0.96
    if re.fullmatch(r"\d{1,6}/(?:19|20)\d{2}/[A-ZĐ0-9]{2,12}", norm):
        return True, 0.92
    if re.fullmatch(r"\d{1,6}/[A-ZĐ]{2,12}", norm):
        return True, 0.84
    if re.fullmatch(r"\d{1,6}/[A-ZĐ0-9\-\.]{2,25}", norm):
        return True, 0.72
    if (
        any(ch.isdigit() for ch in norm)
        and ("/" in norm or "-" in norm)
        and re.fullmatch(r"[A-ZĐ0-9]{1,14}(?:[-/][A-ZĐ0-9\.]{1,18}){1,4}", norm)
    ):
        return True, 0.90
    return False, 0.25


def has_confusable_digit_diff(norm_a: str | None, norm_b: str | None) -> bool:
    """Return True if two normalized doc numbers differ ONLY by OCR-confusable digits in numeric prefix."""
    if not norm_a or not norm_b:
        return False
    a_parts = norm_a.split("/", 1)
    b_parts = norm_b.split("/", 1)
    if len(a_parts) != 2 or len(b_parts) != 2:
        return False
    if a_parts[1] != b_parts[1] or len(a_parts[0]) != len(b_parts[0]):
        return False
    diffs = [(ca, cb) for ca, cb in zip(a_parts[0], b_parts[0]) if ca != cb]
    return bool(diffs) and all(pair in CONFUSABLE_DIGIT_PAIRS for pair in diffs)


def _is_non_primary_doc_line(ln: LineSpan) -> bool:
    up = ln.ascii_upper
    if is_signature_metadata_line(up) or is_incoming_stamp_line(up):
        return True
    if re.match(r"^(?:YOUR\s+REF|REFERENCE\s+TO|IN\s+REPLY\s+TO)\b", up):
        return True
    # Only reject citation context when the line does NOT start with "SO:" or English ref label
    if not re.match(r"^(?:SO|5O|S6|OUR\s+REF|REF|LETTER\s+NO|NO)\b", up) and _CITED_NUMBER_CONTEXT_RE.search(up):
        return True
    return False


def _is_valid_en_ref_candidate(cand: str, full_line: str, match_start: int) -> bool:
    if not cand or not any(ch.isdigit() for ch in cand):
        return False
    if _looks_like_date_fraction(full_line, match_start, cand):
        return False
    # Reject bare ISO or numeric dates like 2026-11-15 or 15-11-2026
    if re.fullmatch(r"(?:19|20)\d{2}[-/][01]?\d[-/][0-3]?\d", cand) or re.fullmatch(
        r"[0-3]?\d[-/][01]?\d[-/](?:19|20)\d{2}", cand
    ):
        return False
    return ("/" in cand or "-" in cand) and len(cand) >= 4


def _looks_like_date_fraction(text: str, match_start: int, match_str: str) -> bool:
    """Avoid treating '29/07/2026', '22/7/2026', or '260518/...' as a doc number."""
    stripped = match_str.strip()
    if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", stripped):
        return True
    lead_num = re.split(r"[\s/\-_]", stripped, maxsplit=1)[0]
    if lead_num.isdigit() and is_compact_date_digits(lead_num):
        return True
    prefix_ctx = text[max(0, match_start - 15) : match_start].lower()
    if any(tok in prefix_ctx for tok in ("ngay", "ngày", "ngây")):
        return True
    return False


def extract_doc_number(
    layout: DocumentLayout,
    scorer: ConfidenceScorer | None = None,
) -> FieldTrace:
    """Extract document number & symbol strictly from page 1 header zone (ignoring body citations)."""
    scorer = scorer or ConfidenceScorer()
    candidates = layout.number_date_lines()

    matched_line: LineSpan | None = None
    raw_val: str | None = None
    rule_name = "none"
    structure_conf = 0.0
    rule_conf = 0.0

    # 1. Explicit "Số:" / "SỐ:" labeled match in header lines
    for idx, ln in enumerate(candidates):
        if _is_non_primary_doc_line(ln):
            continue
        m = _DOC_NUM_LABELED_RE.search(ln.text)
        if m:
            cand_raw = re.sub(r"\s+", " ", m.group(1)).strip(" .;,:")
            if not _looks_like_date_fraction(ln.text, m.start(1), cand_raw):
                raw_val = cand_raw
                matched_line = ln
                rule_name = "regex_doc_number_labeled"
                structure_conf = 0.96
                rule_conf = 0.96
                break

        # Adjacent split line: "Số:" on line i, "8291/UBND-KTN" on line i+1
        if _LABEL_ONLY_RE.match(ln.text.strip()) and idx + 1 < len(candidates):
            nxt = candidates[idx + 1]
            if not _is_non_primary_doc_line(nxt):
                m_next = (
                    _DOC_NUM_TYPED_STANDALONE_RE.search(nxt.text)
                    or _DOC_NUM_AGENCY_STANDALONE_RE.search(nxt.text)
                    or _DOC_NUM_SIMPLE_STANDALONE_RE.search(nxt.text)
                )
                if m_next:
                    raw_val = re.sub(r"\s+", " ", m_next.group(1)).strip(" .;,:")
                    matched_line = nxt
                    rule_name = "regex_doc_number_split_line"
                    structure_conf = 0.93
                    rule_conf = 0.92
                    break

    # 1b. English labeled reference/letter numbers ("Our Ref:", "Ref.:", "Letter No.:", "No.:")
    if raw_val is None:
        for idx, ln in enumerate(candidates):
            if _is_non_primary_doc_line(ln):
                continue
            if re.match(r"^YOUR\s+REF\b", ln.ascii_upper):
                continue
            m_en = _EN_DOC_NUM_LABELED_RE.search(ln.text)
            if m_en:
                cand_raw = re.sub(r"\s+", " ", m_en.group(1)).strip(" .;,:")
                if _is_valid_en_ref_candidate(cand_raw, ln.text, m_en.start(1)):
                    raw_val = cand_raw
                    matched_line = ln
                    rule_name = "regex_en_doc_number_labeled"
                    structure_conf = 0.94
                    rule_conf = 0.94
                    break
            if _EN_LABEL_ONLY_RE.match(ln.text.strip()) and idx + 1 < len(candidates):
                nxt = candidates[idx + 1]
                if not _is_non_primary_doc_line(nxt):
                    m_next = _EN_REF_CODE_STANDALONE_RE.search(nxt.text)
                    if m_next:
                        cand_raw = re.sub(r"\s+", "", m_next.group(1)).strip(" .;,:")
                        if _is_valid_en_ref_candidate(cand_raw, nxt.text, m_next.start(1)):
                            raw_val = cand_raw
                            matched_line = nxt
                            rule_name = "regex_en_doc_number_split_line"
                            structure_conf = 0.90
                            rule_conf = 0.90
                            break

    # 2. Standalone typed Decree-30 pattern in header ("125/QĐ-UBND")
    if raw_val is None:
        for ln in candidates:
            if _is_non_primary_doc_line(ln):
                continue
            m = _DOC_NUM_TYPED_STANDALONE_RE.search(ln.text)
            if m:
                raw_val = re.sub(r"\s+", " ", m.group(1)).strip(" .;,:")
                matched_line = ln
                rule_name = "regex_doc_number_standalone"
                structure_conf = 0.88
                rule_conf = 0.88
                break

    # 3. Standalone general agency pattern in header ("8291/UBND-KTN") when "Số:" label was stamped/missing
    if raw_val is None:
        for ln in candidates:
            if _is_non_primary_doc_line(ln):
                continue
            # Check top 12 header lines only for unlabeled agency codes
            if ln.line_index > 12:
                continue
            m = _DOC_NUM_AGENCY_STANDALONE_RE.search(ln.text)
            if m:
                cand_raw = re.sub(r"\s+", " ", m.group(1)).strip(" .;,:")
                if not _looks_like_date_fraction(ln.text, m.start(1), cand_raw):
                    raw_val = cand_raw
                    matched_line = ln
                    rule_name = "regex_doc_number_agency_standalone"
                    structure_conf = 0.86
                    rule_conf = 0.84
                    break

    # 3b. Standalone 3-part year/agency code (e.g. "068/2026/SIYUANLAOHEHAIYAN") or Chinese red-header doc number
    if raw_val is None:
        for ln in candidates:
            if _is_non_primary_doc_line(ln) or ln.line_index > 16:
                continue
            m_yr = re.search(r"\b([0-9]{1,6}\s*/\s*(?:19|20)\d{2}\s*/\s*[A-ZĐ]{2,32})\b", ln.text)
            if m_yr:
                raw_val = re.sub(r"\s+", "", m_yr.group(1)).strip(" .;,:")
                matched_line = ln
                rule_name = "regex_doc_number_year_agency_standalone"
                structure_conf = 0.88
                rule_conf = 0.88
                break
            m_cn = _CN_DOC_NUM_RE.search(ln.text)
            if m_cn:
                raw_val = re.sub(r"\s+", "", m_cn.group(1)).strip()
                matched_line = ln
                rule_name = "regex_cn_doc_number"
                structure_conf = 0.86
                rule_conf = 0.86
                break

    # 3c. Technical standard / norm code on cover page (e.g. "TB 10001-2016", "TCVN 11823-2017", "QCVN 02:2022/BXD")
    if raw_val is None:
        for ln in candidates:
            if _is_non_primary_doc_line(ln) or ln.line_index > 18:
                continue
            std_code = extract_standard_code(ln.text)
            if std_code:
                raw_val = std_code
                matched_line = ln
                rule_name = "regex_standard_code"
                structure_conf = 0.95
                rule_conf = 0.94
                break

    if raw_val is None:
        # Check if handwritten digits landed on an adjacent line right before/after a blank "/SUFFIX" line
        for idx, ln in enumerate(candidates):
            if _is_non_primary_doc_line(ln):
                continue
            m_blank = _DOC_NUM_BLANK_RE.search(ln.text)
            if not m_blank:
                continue
            suffix = compact_doc_number_separators(m_blank.group(1))
            neighbor_indices = [idx - 1, idx + 1]
            for nb_idx in neighbor_indices:
                if 0 <= nb_idx < len(candidates):
                    nb_ln = candidates[nb_idx]
                    if _is_non_primary_doc_line(nb_ln):
                        continue
                    m_dig = _BARE_DIGITS_LINE_RE.match(nb_ln.text)
                    if m_dig and "-" in suffix:
                        raw_val = f"{m_dig.group(1)}/{suffix}"
                        matched_line = ln
                        rule_name = "regex_doc_number_handwritten_split_line"
                        structure_conf = 0.90
                        rule_conf = 0.88
                        break
            if raw_val is not None:
                break

    if raw_val is None:
        for ln in candidates:
            if _DOC_NUM_BLANK_RE.search(ln.text) and (
                re.search(r"(?:S[ốoóồộỗổ]|SO|S6)\s*[:\.]?", ln.text, re.IGNORECASE)
                or "-" in ln.text
            ):
                rule_name = "blank_doc_number_placeholder"
                matched_line = ln
                break
        fallback_source = (
            matched_line.text_source
            if matched_line
            else (
                candidates[0].text_source
                if candidates
                else layout.page_sources.get(1, TextSource.UNKNOWN)
            )
        )
        return FieldTrace(
            field_name="doc_number",
            raw_extracted_value=None,
            normalized_value=None,
            current_value=None,
            source_page=matched_line.page_number if matched_line else 1,
            bbox=matched_line.bbox if matched_line else None,
            confidence_score=0.0,
            confidence_breakdown=scorer.build_breakdown(
                text_source=fallback_source,
                ocr_confidence=matched_line.ocr_confidence if matched_line else None,
                structure_confidence=0.0,
                rule_confidence=0.0,
                dictionary_fuzzy_confidence=0.0,
            ),
            extraction_method=ExtractionMethod.REGEX,
            extraction_rule=rule_name,
            text_source=fallback_source,
            review_status=ReviewStatus.REVIEW_REQUIRED,
        )

    assert matched_line is not None
    normalized_val = normalize_doc_number(raw_val)
    display_val = compact_doc_number_separators(raw_val)
    valid_struct, struct_score = is_valid_doc_number_structure(normalized_val)
    effective_struct = min(structure_conf, struct_score) if valid_struct else 0.35
    dict_conf = 0.95 if "-" in normalized_val else 0.78

    breakdown = scorer.build_breakdown(
        text_source=matched_line.text_source,
        ocr_confidence=matched_line.ocr_confidence,
        structure_confidence=effective_struct,
        rule_confidence=rule_conf,
        dictionary_fuzzy_confidence=dict_conf,
    )
    status = scorer.classify_confidence(breakdown.combined_confidence)

    return FieldTrace(
        field_name="doc_number",
        raw_extracted_value=raw_val,
        normalized_value=normalized_val,
        current_value=display_val,
        source_page=matched_line.page_number,
        bbox=matched_line.bbox,
        confidence_score=breakdown.combined_confidence,
        confidence_breakdown=breakdown,
        extraction_method=ExtractionMethod.REGEX,
        extraction_rule=rule_name,
        text_source=matched_line.text_source,
        review_status=status,
        candidates=[
            {
                "value": raw_val,
                "normalized": normalized_val,
                "count": 1,
                "sources": [matched_line.text_source.value],
                "max_ocr_conf": breakdown.ocr_confidence,
            }
        ],
    )
