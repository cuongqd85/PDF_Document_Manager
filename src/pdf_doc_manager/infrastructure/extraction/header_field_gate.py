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

# Detect blank day or blank month parts even when PDF text extraction collapses spaces:
# e.g. "ngày   tháng 05 năm 2026", "ngày tháng 05 năm 2026", "ngày ... tháng ... năm 2026"
_BLANK_DATE_PART_RE = re.compile(
    r"\bng[àaáảãạ]y[\s.\u2026_\-/]*th[áaàảãạ]ng\b|\bth[áaàảãạ]ng[\s.\u2026_\-/]*n[ăaằắẵặ]m\b",
    re.IGNORECASE,
)

# ND30 administrative document markers in Page 1 header (both accented UTF-8 and unaccented ASCII)
_ND30_MARKER_RE = re.compile(
    r"CỘNG\s+HÒA\s+XÃ\s+HỘI|CONG\s+HOA\s+XA\s+HOI|\bS[ốo]\s*:|\bV/v\b|K[íi]nh\s+g[ửu]i",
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
    """Return True when Page 1 header contains Decree 30 administrative document cues."""
    return _ND30_MARKER_RE.search(header_slice(page1_text)) is not None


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
    # Inspect normalized [x0, y0, x1, y1] or dict rectangles if provided by pdf_engine
    field_y_ranges: list[tuple[float, float]] = []
    lines = getattr(layout1, "header_lines", None) or getattr(layout1, "lines", None) or []
    for ln in lines[:20]:
        text = str(getattr(ln, "text", "") or "")
        if re.search(r"\bS[ốo]\s*:|ng[àa]y\b|th[áa]ng\b", text, re.IGNORECASE):
            bbox = getattr(ln, "bbox", None)
            if bbox is not None:
                y0 = float(getattr(bbox, "y0", 0.0) or 0.0)
                y1 = float(getattr(bbox, "y1", 0.0) or 0.0)
                if y1 > y0:
                    field_y_ranges.append((y0, y1))

    for rect in annot_rects:
        if isinstance(rect, dict):
            ry0 = float(rect.get("y0", 0.0) or 0.0)
            ry1 = float(rect.get("y1", 0.0) or 0.0)
        elif isinstance(rect, (list, tuple)) and len(rect) >= 4:
            ry0, ry1 = float(rect[1]), float(rect[3])
        else:
            continue
        if ry1 < ry0:
            ry0, ry1 = ry1, ry0
        if field_y_ranges:
            for fy0, fy1 in field_y_ranges:
                if ry0 <= fy1 and ry1 >= fy0:
                    return True
        else:
            # Conservative top header band (12%..38% of page height) when line bboxes are absent
            if ry0 <= 0.38 and ry1 >= 0.12:
                return True
    return False
