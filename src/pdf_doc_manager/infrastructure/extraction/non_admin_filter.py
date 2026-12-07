"""Page 1 fast filter for non-administrative PDFs (drawings, diagrams, blank/photo scans)."""

from __future__ import annotations

import re

from pdf_doc_manager.domain.models import PageContent
from pdf_doc_manager.infrastructure.extraction.normalizer import to_matching_upper

# Core administrative phrases (checked accent-insensitively on uppercase text).
# Note: Intentionally excludes generic CAD title-block words like "NGAY", "THANG", "NAM", "SO:".
_ADMIN_PHRASES: tuple[str, ...] = (
    "CONG HOA",
    "DOC LAP",
    "UY BAN",
    "UBND",
    "QUYET DINH",
    "CONG VAN",
    "THONG BAO",
    "TO TRINH",
    "BAO CAO",
    "KE HOACH",
    "BIEN BAN",
    "HOP DONG",
    "CONG TY",
    "NGAN HANG",
    "TAP DOAN",
    "TONG CONG TY",
    "LIEN DANH",
    "KHO BAC",
    "PHU LUC",
    "HO SO THIET KE",
    "THIET KE KY THUAT",
    "THIET KE BAN VE THI CONG",
    "THIET KE CO SO",
    "THUYET MINH THIET KE",
    "THUYET MINH TINH TOAN",
    "BIEN PHAP THI CONG",
    "BANG TIEN DO",
    "TIEN DO THI CONG",
    "TIEN DO TONG THE",
    "BIEU DO TIEN DO",
    "KE HOACH TIEN DO",
    "TIEN DO THUC HIEN",
    "MASTER SCHEDULE",
    "CONSTRUCTION SCHEDULE",
    "KINH GUI",
    "OUR REF",
    "YOUR REF",
    "LETTER NO",
    "MINUTES OF MEETING",
    "SUBJECT:",
    "ATTENTION:",
    "ATTN:",
    "FIDIC",
    "CONTRACT NO",
    "NOTICE TO",
    "YOURS FAITHFULLY",
    "YOURS SINCERELY",
    "SINCERELY,",
    "PROJECT DIRECTOR",
    "TEAM LEADER",
    "CHIEF RESIDENT ENGINEER",
    "GENERAL DIRECTOR",
    "DEPUTY GENERAL DIRECTOR",
)

# Boundary-checked short Vietnamese administrative keywords
_ADMIN_KEYWORD_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bBO\s+[A-Z]{2,}"),
    re.compile(r"\bSO\s+[A-Z]{2,}"),
    re.compile(r"\bBAN\s+[A-Z]{2,}"),
    re.compile(r"\bGIAY\b"),
)

# CAD / drawing tokens that should NOT count as administrative prose
_DRAWING_SIGNAL_RE = re.compile(
    r"(?:\bBAN\s+VE\b|\bMAT\s+BANG\b|\bMAT\s+CAT\b|\bTRAC\s+DOC\b|\bTRAC\s+NGANG\b|"
    r"\bBINH\s+DO\b|\bTY\s+LE\s*[:\s]*1\s*:\s*\d+|\bKHUNG\s+TEN\b|\bBVTC\b|"
    r"\bDRAWING\s*(?:NO\.?|TITLE)\b|\bSCALE\s*[:\s]*1\s*:\s*\d+)",
    re.IGNORECASE,
)

_CAD_LABEL_TOKEN_RE = re.compile(
    r"^(?:[A-Z]\d?-[A-Z]\d?|1:\d+|KM\d+\+\d+|D\d+|R\d+|L=\d+|[A-Z]\d+)$"
)
_ASCII_GARBAGE_CHARS_RE = re.compile(r"[\\|=*^<>{}_@#$]")


def _has_real_admin_keyword(upper_text: str) -> bool:
    for phrase in _ADMIN_PHRASES:
        if phrase in upper_text:
            return True
    for rx in _ADMIN_KEYWORD_RES:
        if rx.search(upper_text):
            return True
    return False


# v1.2.2: bid submission / contractor capability forms (Hồ sơ dự thầu / Năng lực nhà thầu)
BID_FORM_PHRASES: tuple[str, ...] = (
    "DON DU THAU",
    "BANG TOT NGHIEP",
    "SO YEU LY LICH",
    "BANG CAN DOI KE TOAN",
    "BIEU DO HUY DONG",
    "BAO CAO TAI CHINH",
    "GIAY CHUNG NHAN DANG KY DOANH NGHIEP",
    "BANG DE XUAT NHAN SU",
    "BANG KE KHAI THIET BI",
)
BID_FOLDER_SEGMENTS: tuple[str, ...] = ("HSMT", "HSDT")


def is_bid_form_text(raw_text: str | None) -> bool:
    """Return True when page text contains typical bid/contractor-capability form headings."""
    if not raw_text:
        return False
    up = to_matching_upper(raw_text[:6000])
    return any(phrase in up for phrase in BID_FORM_PHRASES)


def is_bid_folder_segment(segment: str | None) -> bool:
    """Return True for HSMT / HSDT folder names (also 'HSDT - Nha thau', 'HO SO DU THAU')."""
    up = to_matching_upper(segment or "")
    if not up:
        return False
    first_token = re.split(r"[\s\-_\.]+", up, maxsplit=1)[0]
    return first_token in BID_FOLDER_SEGMENTS or "HO SO DU THAU" in up or "HO SO NANG LUC" in up


def is_large_format_cad_page(page: PageContent) -> bool:
    """Return True if PDF page dimensions clearly represent A2/A1/A0 or long CAD strip sheets."""
    pw = float(page.page_width or 0.0)
    ph = float(page.page_height or 0.0)
    if pw <= 0.0 or ph <= 0.0:
        return False
    longest = max(pw, ph)
    shortest = max(1.0, min(pw, ph))
    aspect = longest / shortest
    # A3 is 842 x 1191 pt; >= 1350 pt catches A2/A1/A0, and >= 1050 pt with aspect >= 1.95 catches strips
    return longest >= 1350.0 or (longest >= 1050.0 and aspect >= 1.95)


def compute_garbage_or_single_char_ratio(raw_text: str) -> float:
    """Compute share of tokens that are 1-char fragments, CAD labels, or ASCII garbage symbols."""
    tokens = (raw_text or "").split()
    if not tokens:
        return 0.0
    bad = 0
    for tok in tokens:
        stripped = tok.strip()
        if not stripped:
            continue
        if len(stripped) == 1:
            bad += 1
            continue
        if _ASCII_GARBAGE_CHARS_RE.search(stripped):
            bad += 1
            continue
        up_clean = to_matching_upper(stripped).strip(".,;:!?()[]{}\"'/-_")
        if not up_clean or len(up_clean) == 1 or _CAD_LABEL_TOKEN_RE.match(up_clean):
            bad += 1
            continue
        if sum(1 for ch in up_clean if ch.isalpha()) == 0 and len(up_clean) <= 3:
            bad += 1
    return float(bad) / float(len(tokens))


def _count_meaningful_words(upper_text: str) -> int:
    count = 0
    for tok in upper_text.split():
        clean = tok.strip(".,;:!?()[]{}\"'/-_")
        if len(clean) < 2:
            continue
        if _CAD_LABEL_TOKEN_RE.match(clean):
            continue
        alpha_count = sum(1 for ch in clean if ch.isalpha())
        if alpha_count >= 2:
            count += 1
    return count


def assess_page1_administrative(
    page1: PageContent,
    *,
    pre_ocr: bool = False,
) -> tuple[bool, str]:
    """Return `(is_non_administrative, reason)` for fast-skipping non-admin PDFs on Page 1.

    When `pre_ocr=True`, runs BEFORE OCR fallback: blocks oversized A0/A1/A2 CAD drawings and
    high-garbage/single-char CAD sheets unless clean administrative text is already present, while
    allowing image-only/empty normal-size (A4/A3) scanned pages to proceed into OCR.
    """
    raw = page1.raw_text or ""
    up = to_matching_upper(raw)
    has_admin = _has_real_admin_keyword(up) if up else False
    garbage_ratio = compute_garbage_or_single_char_ratio(raw)
    meaningful_words = _count_meaningful_words(up) if up else 0
    drawing_hits = len(_DRAWING_SIGNAL_RE.findall(up)) if up else 0

    if is_large_format_cad_page(page1) and not (has_admin and garbage_ratio <= 0.35):
        return (
            True,
            f"large_format_cad_page({float(page1.page_width or 0):.0f}x{float(page1.page_height or 0):.0f}pt)",
        )

    if pre_ocr:
        if len(raw.strip()) < 20:
            return False, "awaiting_ocr_normal_page"
        if not has_admin:
            if garbage_ratio > 0.35:
                return True, f"pre_ocr_high_garbage_no_admin(ratio={garbage_ratio:.2f})"
            if drawing_hits >= 2 and meaningful_words < 80:
                return (
                    True,
                    f"pre_ocr_technical_drawing(hits={drawing_hits},words={meaningful_words})",
                )
        return False, "pre_ocr_pass_to_pipeline"

    if not up:
        return True, "empty_page1"

    if has_admin:
        if garbage_ratio > 0.55 and meaningful_words < 15:
            return True, f"extreme_garbage(ratio={garbage_ratio:.2f})"
        return False, "admin_keyword_found"

    if garbage_ratio > 0.35:
        return True, f"high_garbage_no_admin(ratio={garbage_ratio:.2f})"
    if meaningful_words < 25:
        return True, f"sparse_non_admin_text(words={meaningful_words})"
    if drawing_hits >= 2 and meaningful_words < 80:
        return True, f"technical_drawing_page1(hits={drawing_hits},words={meaningful_words})"
    if meaningful_words < 60:
        return True, f"no_admin_keywords(words={meaningful_words})"
    return False, "sufficient_prose_text"
