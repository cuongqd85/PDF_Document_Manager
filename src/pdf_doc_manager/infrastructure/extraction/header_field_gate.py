"""Shared Page-1 native header validation gate for Tier 1 AI routing and HeaderOcrAnalyzer."""

from __future__ import annotations

import enum
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from pdf_doc_manager.domain.enums import ReviewStatus
from pdf_doc_manager.domain.models import FieldTrace
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    is_valid_doc_number_structure,
)
from pdf_doc_manager.infrastructure.pdf.text_quality import (
    strip_digital_signature_overlay,
)

# Detect blank day or blank month parts even when PDF text extraction collapses spaces:
# e.g. "ngày   tháng 05 năm 2026", "ngày tháng 05 năm 2026", "ngày ... tháng ... năm 2026"
_BLANK_DATE_PART_RE = re.compile(
    r"\bng[àaáảãạ]y[\s.\u2026_\-/]*th[áaàảãạ]ng\b|\bth[áaàảãạ]ng[\s.\u2026_\-/]*n[ăaằắẵặ]m\b",
    re.IGNORECASE,
)

# ND30 / corporate / bank administrative document markers in Page 1 header (accented UTF-8 & ASCII)
_ND30_MARKER_RE = re.compile(
    r"CỘNG\s+HÒA\s+XÃ\s+HỘI|CONG\s+HOA\s+XA\s+HOI|"
    r"ĐỘC\s+LẬP\s*[-–—]\s*TỰ\s+DO|DOC\s+LAP\s*[-–—]\s*TU\s+DO|"
    r"\bS[ốo]\s*[:\.]|\bS[ốo]\s+\d{1,6}\s*/|"
    r"\bV/v\b|\bV[ềe]\s+vi[ệe]c\b|K[íi]nh\s+g[ửu]i|"
    r"\bNG[ÂA]N\s+H[ÀA]NG\s+(?:TMCP|NH[ÀA]\s+N[ƯU][ỚO]C)\b|"
    r"(?:^|\n)\s*(?:QUY[ẾE]T\s+Đ[ỊI]NH|TH[ÔO]NG\s+B[ÁA]O|T[ỜO]\s+TR[ÌI]NH|C[ÔO]NG\s+V[ĂA]N)\b",
    re.IGNORECASE,
)

_ADMIN_FILENAME_CUE_RE = re.compile(
    r"(?:^|[_\-\s])(?:VB|CV|QD|TB|TTR|BC|BB|GM|KH|HD|PLHD|BQLDA|UBND|NGAN_HANG|VPB)(?:[_\-\s\d\.]|$)",
    re.IGNORECASE,
)

_MIN_ISSUE_DATE = date(1945, 9, 2)


class Tier1Verdict(enum.Enum):
    """Multi-state routing verdict for Page 1 native text evaluation."""

    ACCEPT = "accept"
    NEEDS_HEADER_RECOVERY = "needs_header"
    NON_ADMIN_NATIVE = "non_admin_native"
    REJECT = "reject"


@dataclass(frozen=True, slots=True)
class NativeHeaderVerdict:
    """Result of evaluating Page 1 native doc_number, issuer_name, and issue_date."""

    reasons: tuple[str, ...]

    @property
    def all_valid(self) -> bool:
        return not self.reasons

    @property
    def has_valid_doc_number(self) -> bool:
        return (
            "BLANK_DOC_NUMBER_PLACEHOLDER" not in self.reasons
            and "INVALID_DOC_NUMBER" not in self.reasons
        )

    @property
    def has_valid_issuer(self) -> bool:
        return "INVALID_ISSUER" not in self.reasons

    @property
    def has_valid_issue_date(self) -> bool:
        return (
            "BLANK_ISSUE_DATE" not in self.reasons
            and "INVALID_ISSUE_DATE" not in self.reasons
        )


def header_slice(page1_text: str | None, max_lines: int = 20) -> str:
    """Return NFC-normalized top non-empty header lines of Page 1."""
    text = unicodedata.normalize("NFC", page1_text or "")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[:max_lines])


def has_blank_issue_date(page1_text: str | None) -> bool:
    """Return True when Page 1 header has a blank day or blank month placeholder."""
    return _BLANK_DATE_PART_RE.search(header_slice(page1_text)) is not None


def has_nd30_header_markers(page1_text: str | None) -> bool:
    """Return True when Page 1 header contains Decree 30 / corporate / bank letter cues."""
    return _ND30_MARKER_RE.search(header_slice(page1_text)) is not None


def is_signature_overlay_only_text(page1_text: str | None) -> bool:
    """Return True when Page 1 native text is ONLY a digital-signature stamp (VGCA/CA) over a scanned page."""
    normalized = unicodedata.normalize("NFC", page1_text or "").strip()
    if not normalized:
        return False
    non_sig, removed = strip_digital_signature_overlay(normalized)
    if removed < 2:
        return False
    non_sig_chars = sum(1 for c in non_sig if not c.isspace())
    non_sig_words = len([w for w in non_sig.split() if any(ch.isalnum() for ch in w)])
    return non_sig_chars < 90 or non_sig_words < 14


def has_admin_filename_cues(file_name: str | None) -> bool:
    """Return True when filename carries clear administrative document prefixes/codes (e.g. VB_2591, CV_2205)."""
    if not file_name:
        return False
    return _ADMIN_FILENAME_CUE_RE.search(file_name) is not None


def is_plausible_issue_date(
    iso_value: str | None,
    *,
    today: date | None = None,
) -> bool:
    """Check whether an ISO YYYY-MM-DD issue date is within a plausible legal range."""
    if not iso_value:
        return False
    try:
        parsed = date.fromisoformat(str(iso_value).strip()[:10])
    except ValueError:
        return False
    ref_today = today or date.today()
    return _MIN_ISSUE_DATE <= parsed <= ref_today + timedelta(days=7)


def evaluate_native_header_fields(
    page1_text: str | None,
    dn: FieldTrace | None,
    iss: FieldTrace | None,
    dt: FieldTrace | None,
    *,
    blank_suffix: str | None,
    today: date | None = None,
) -> NativeHeaderVerdict:
    """Single source-of-truth native header gate shared by Tier 1 routing and HeaderOcrAnalyzer."""
    reasons: list[str] = []

    if blank_suffix is not None or (
        dn is not None and dn.extraction_rule == "blank_doc_number_placeholder"
    ):
        reasons.append("BLANK_DOC_NUMBER_PLACEHOLDER")
    elif not (
        dn is not None
        and dn.normalized_value
        and re.match(r"^\d+", dn.normalized_value)
        and is_valid_doc_number_structure(dn.normalized_value)[0]
        and dn.review_status != ReviewStatus.REVIEW_REQUIRED
        and dn.confidence_score >= 0.85
    ):
        reasons.append("INVALID_DOC_NUMBER")

    if not (
        iss is not None
        and iss.current_value
        and len(iss.current_value.strip()) >= 4
        and iss.confidence_score >= 0.70
    ):
        reasons.append("INVALID_ISSUER")

    if has_blank_issue_date(page1_text):
        reasons.append("BLANK_ISSUE_DATE")
    elif not (
        dt is not None
        and dt.normalized_value
        and is_plausible_issue_date(dt.normalized_value, today=today)
        and dt.review_status != ReviewStatus.REVIEW_REQUIRED
        and dt.confidence_score >= 0.85
    ):
        reasons.append("INVALID_ISSUE_DATE")

    return NativeHeaderVerdict(tuple(reasons))


def overlaps_header_field_lines(
    annot_rects: list[Any] | tuple[Any, ...],
    layout1: Any,
) -> bool:
    """Return True if any normalized annotation rect intersects the doc-number/date header band."""
    if not annot_rects:
        return False
    # Normalize line bboxes to top-down [0..1] ratios so both PDF_TEXT (bottom-up pt)
    # and OCR (top-down px) match normalized `header_annot_rects` accurately.
    field_y_ranges: list[tuple[float, float]] = []
    lines = getattr(layout1, "header_lines", None) or getattr(layout1, "lines", None) or []
    for ln in lines[:20]:
        text = str(getattr(ln, "text", "") or "")
        if re.search(r"\bS[ốo]\s*:|ng[àa]y\b|th[áa]ng\b", text, re.IGNORECASE):
            bbox = getattr(ln, "bbox", None)
            if bbox is not None:
                y0 = float(getattr(bbox, "y0", 0.0) or 0.0)
                y1 = float(getattr(bbox, "y1", 0.0) or 0.0)
                ph = float(getattr(bbox, "page_height", 0.0) or 0.0)
                if y1 > y0:
                    if ph > 1.0 and max(y0, y1) > 1.5:
                        src = getattr(ln, "text_source", None)
                        is_pdf_bottom_up = getattr(src, "value", "") == "PDF_TEXT"
                        if is_pdf_bottom_up:
                            ny0 = max(0.0, min(1.0, (ph - y1) / ph))
                            ny1 = max(0.0, min(1.0, (ph - y0) / ph))
                        else:
                            ny0 = max(0.0, min(1.0, y0 / ph))
                            ny1 = max(0.0, min(1.0, y1 / ph))
                        field_y_ranges.append((min(ny0, ny1), max(ny0, ny1)))
                    else:
                        field_y_ranges.append((y0, y1))

    for rect in annot_rects:
        if isinstance(rect, dict):
            if "y0" in rect or "y1" in rect:
                ry0 = float(rect.get("y0", 0.0) or 0.0)
                ry1 = float(rect.get("y1", 0.0) or 0.0)
            else:
                continue
        elif isinstance(rect, (list, tuple)) and len(rect) >= 4:
            ry0, ry1 = float(rect[1]), float(rect[3])
        else:
            continue
        if ry1 < ry0:
            ry0, ry1 = ry1, ry0
        if field_y_ranges:
            for fy0, fy1 in field_y_ranges:
                # Allow small vertical padding (~2% page height) for stamps placed slightly off-baseline
                if ry0 <= fy1 + 0.02 and ry1 >= fy0 - 0.02:
                    return True
        else:
            # Conservative top header band (5%..42% of page height) when line bboxes are absent
            if ry0 <= 0.42 and ry1 >= 0.05:
                return True
    return False


_NON_LETTER_STAGE2_SKIP_TYPES: frozenset[str] = frozenset(
    {
        "bản vẽ",
        "bảng biểu",
        "bảng tổng hợp",
        "hồ sơ thiết kế",
        "báo cáo nghiên cứu khả thi",
        "báo cáo nghiên cứu tiền khả thi",
        "báo cáo khảo sát",
        "chỉ dẫn kỹ thuật",
        "dự toán",
        "dự toán / bảng giá",
        "bảng tiến độ",
        "tiêu chuẩn",
        "quy chuẩn",
        "chứng chỉ / co-cq",
        "chứng chỉ",
        "phi văn bản",
        "hồ sơ dự thầu",
        "hồ sơ mời thầu",
    }
)


def evaluate_stage1_needs_header_zoom(result: Any) -> tuple[bool, tuple[str, ...]]:
    """Return `(should_escalate, reasons)` deciding if Stage 1 needs Stage 2 240-DPI Header Zoom (A9/D2)."""
    rev = getattr(result, "review_status", None)
    if rev is not None and getattr(rev, "value", "") == "SKIPPED_NON_TEXT":
        return False, ()

    traces = getattr(result, "field_traces", {}) or {}
    dn = getattr(result, "doc_number", None)
    dt = getattr(result, "issue_date", None)
    iss = getattr(result, "issuer_name", None)
    dtype = getattr(result, "doc_type", None)

    dtype_low = str(dtype or "").strip().lower()
    if dtype_low in _NON_LETTER_STAGE2_SKIP_TYPES:
        return False, ()

    has_admin_cues = bool(iss or dtype or dn)
    if not has_admin_cues:
        return False, ()

    reasons: list[str] = []
    dn_str = str(dn or "").strip()
    dn_trace = traces.get("doc_number")
    dn_conf = float(getattr(dn_trace, "confidence_score", 0.0) or 0.0) if dn_trace else 0.0
    if not dn_str or "?" in dn_str or "..." in dn_str:
        reasons.append("STAGE1_MISSING_DOC_NUMBER")
    elif not is_valid_doc_number_structure(dn_str)[0]:
        reasons.append("STAGE1_INVALID_DOC_NUMBER")
    elif dn_conf < 0.80:
        reasons.append("STAGE1_LOW_CONF_DOC_NUMBER")

    dt_str = str(dt or "").strip()
    dt_trace = traces.get("issue_date")
    dt_conf = float(getattr(dt_trace, "confidence_score", 0.0) or 0.0) if dt_trace else 0.0
    if not dt_str:
        reasons.append("STAGE1_MISSING_ISSUE_DATE")
    elif not is_plausible_issue_date(dt_str):
        reasons.append("STAGE1_IMPLAUSIBLE_ISSUE_DATE")
    elif dt_conf < 0.80:
        reasons.append("STAGE1_LOW_CONF_ISSUE_DATE")

    iss_str = str(iss or "").strip()
    if not iss_str:
        reasons.append("STAGE1_MISSING_ISSUER")

    sum_str = str(getattr(result, "summary", None) or "").strip()
    if not sum_str:
        reasons.append("STAGE1_MISSING_SUMMARY")

    return bool(reasons), tuple(reasons)


_STAGE2_HEADER_ATTRS: tuple[str, ...] = (
    "doc_number",
    "issue_date",
    "doc_type",
    "issuer_name",
    "summary",
)


def merge_stage2_header_result(
    stage1_result: Any,
    stage2_result: Any,
    *,
    locked_set: set[str] | frozenset[str] = frozenset(),
) -> Any:
    """Field-Scoped Safe Merge: accept improved Stage 2 header fields while strictly preserving Stage 1 Footer & locks."""
    if stage2_result is None:
        return stage1_result

    traces1 = dict(getattr(stage1_result, "field_traces", {}) or {})
    traces2 = dict(getattr(stage2_result, "field_traces", {}) or {})

    # 1. doc_number: adopt if Stage 1 invalid/missing and Stage 2 is structurally valid
    if "doc_number" not in locked_set:
        dn1 = str(getattr(stage1_result, "doc_number", None) or "").strip()
        dn2 = str(getattr(stage2_result, "doc_number", None) or "").strip()
        dn1_ok = bool(dn1 and "?" not in dn1 and "..." not in dn1 and is_valid_doc_number_structure(dn1)[0])
        dn2_ok = bool(dn2 and "?" not in dn2 and "..." not in dn2 and is_valid_doc_number_structure(dn2)[0])
        if dn2_ok and not dn1_ok:
            stage1_result.doc_number = stage2_result.doc_number
            if "doc_number" in traces2:
                traces1["doc_number"] = traces2["doc_number"]

    # 2. issue_date: adopt if Stage 1 missing/implausible and Stage 2 is plausible
    if "issue_date" not in locked_set:
        dt1 = str(getattr(stage1_result, "issue_date", None) or "").strip()
        dt2 = str(getattr(stage2_result, "issue_date", None) or "").strip()
        if dt2 and is_plausible_issue_date(dt2) and not (dt1 and is_plausible_issue_date(dt1)):
            stage1_result.issue_date = stage2_result.issue_date
            if "issue_date" in traces2:
                traces1["issue_date"] = traces2["issue_date"]

    # 3. Fill other header-only gaps if Stage 1 left them empty (NEVER touch signer_name / signer_title / recipients_to)
    #    For Contracts / Addenda / Minutes, also allow Stage 2 full-page scan to upgrade
    #    single-party issuer_name to "Bên A - Bên B" or replace a short/fragment summary.
    dtype_any = str(
        getattr(stage2_result, "doc_type", None)
        or getattr(stage1_result, "doc_type", None)
        or ""
    ).strip()
    is_contract_or_minutes = dtype_any in (
        "Hợp đồng",
        "Phụ lục hợp đồng",
        "Biên bản",
        "Biên bản nghiệm thu",
        "Contract",
        "Minutes of Meeting",
    )
    for fname in ("issuer_name", "doc_type", "summary"):
        if fname in locked_set:
            continue
        v1 = getattr(stage1_result, fname, None)
        v2 = getattr(stage2_result, fname, None)
        if not v2:
            continue
        should_take = not v1
        if not should_take and is_contract_or_minutes and fname == "issuer_name":
            s1, s2 = str(v1).strip(), str(v2).strip()
            if " - " in s2 and " - " not in s1:
                should_take = True
        elif not should_take and is_contract_or_minutes and fname == "summary":
            s1, s2 = str(v1).strip(), str(v2).strip()
            if len(s1) < 18 and len(s2) >= len(s1) + 10:
                should_take = True
        if should_take:
            setattr(stage1_result, fname, v2)
            if fname in traces2:
                traces1[fname] = traces2[fname]

    stage1_result.field_traces = traces1
    return stage1_result
