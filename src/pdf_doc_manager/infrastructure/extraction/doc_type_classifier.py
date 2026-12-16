"""Document type classifier combining doc number suffix, title, and summary/V/v clues."""

from __future__ import annotations

import re
from pathlib import Path

from rapidfuzz import fuzz

from pdf_doc_manager.domain.confidence import ConfidenceScorer, FuzzyMatchTier
from pdf_doc_manager.domain.enums import ExtractionMethod, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import ExtractionResult, FieldTrace
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    is_standard_code,
    is_valid_doc_number_structure,
)
from pdf_doc_manager.infrastructure.extraction.layout_zones import DocumentLayout, LineSpan
from pdf_doc_manager.infrastructure.extraction.non_admin_filter import (
    is_bid_folder_segment,
    is_bid_form_text,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    load_dictionary,
    to_matching_upper,
)

# Suffix code inside doc number -> canonical Decree 30/2020 document type
_SUFFIX_TO_DOC_TYPE: dict[str, str] = {
    "QĐ": "Quyết định",
    "QD": "Quyết định",
    "NQ": "Nghị quyết",
    "CT": "Chỉ thị",
    "QC": "Quy chế",
    "TB": "Thông báo",
    "TTR": "Tờ trình",
    "BC": "Báo cáo",
    "BB": "Biên bản",
    "HD": "Hướng dẫn",
    "HĐ": "Hợp đồng",
    "CV": "Công văn",
    "KH": "Kế hoạch",
    "PA": "Phương án",
    "ĐA": "Đề án",
    "GUQ": "Giấy ủy quyền",
    "GM": "Giấy mời",
    "GGT": "Giấy giới thiệu",
    "CĐ": "Công điện",
    "CD": "Công điện",
}

_DOC_NUMBER_CODE_RE = re.compile(r"/([A-ZĐ]{1,4})(?:-|/| |$)", re.IGNORECASE)
_VV_RE = re.compile(r"^(?:V/v|V[iIl1\|]v|VỀ VIỆC|VE VIEC)\s*[:\.]?", re.IGNORECASE)
_EN_CODE_TO_DOC_TYPE: dict[str, str] = {
    "MOM": "Minutes of Meeting",
    "LET": "Letter",
    "LTR": "Letter",
    "NTC": "Notice",
    "NOT": "Notice",
    "RPT": "Report",
    "REP": "Report",
    "CON": "Contract",
    "CTR": "Contract",
}
_EN_HEADING_TYPES: tuple[tuple[str, str], ...] = (
    ("MINUTES OF MEETING", "Minutes of Meeting"),
    ("CONTRACT AGREEMENT", "Contract"),
    ("CONTRACT", "Contract"),
    ("NOTICE TO PROCEED", "Notice"),
    ("NOTICE OF CLAIM", "Notice"),
    ("NOTICE", "Notice"),
    ("MONTHLY PROGRESS REPORT", "Report"),
    ("PROGRESS REPORT", "Report"),
    ("TECHNICAL REPORT", "Report"),
    ("REPORT", "Report"),
    ("LETTER", "Letter"),
)


def classify_doc_type(
    layout: DocumentLayout,
    *,
    doc_number_normalized: str | None = None,
    summary_text: str | None = None,
    scorer: ConfidenceScorer | None = None,
) -> tuple[FieldTrace, bool]:
    """Classify Vietnamese administrative document type.

    Combines doc number suffix, title heading, and summary/V/v clues.
    Returns (FieldTrace, has_conflict).
    """
    scorer = scorer or ConfidenceScorer()
    nd30 = load_dictionary("doc_types_nd30.json")
    doc_types = nd30.get("doc_types", [])

    # Build lookup map: ASCII_UPPER -> canonical_name
    canonical_by_upper: dict[str, str] = {}
    for entry in doc_types:
        cname = str(entry["name"])
        canonical_by_upper[to_matching_upper(cname)] = cname

    # 1. Clue from doc_number suffix (or technical standard code like TB 10001-2016 / TCVN / QCVN)
    suffix_type: str | None = None
    if doc_number_normalized:
        if is_standard_code(doc_number_normalized):
            suffix_type = (
                "Quy chuẩn"
                if doc_number_normalized.upper().startswith("QCVN")
                else "Tiêu chuẩn"
            )
        else:
            m_code = _DOC_NUMBER_CODE_RE.search(doc_number_normalized)
            if m_code:
                code_up = m_code.group(1).upper()
                if code_up in _SUFFIX_TO_DOC_TYPE:
                    suffix_type = _SUFFIX_TO_DOC_TYPE[code_up]
                elif code_up == "TT":
                    suffix_type = "Tờ trình" if "TO TRINH" in to_matching_upper(" ".join(l.text for l in layout.header_lines)) else "Thông tư"
            if suffix_type is None:
                for seg in re.split(r"[/\-_\.\s]+", doc_number_normalized.upper()):
                    if seg in _EN_CODE_TO_DOC_TYPE:
                        suffix_type = _EN_CODE_TO_DOC_TYPE[seg]
                        break

    # 2. Clue from title heading in page 1 header / opening lines
    title_type: str | None = None
    title_line: LineSpan | None = None
    title_fuzzy_score: float = 0.0
    title_rule = "none"

    search_lines = [
        ln for ln in layout.lines if ln.page_number == 1 and ln.line_index < 20
    ]

    # Detect V/v / Về việc line early so wrapped subject lines (e.g. "dự án ...") are never misread as headings
    vv_type: str | None = None
    vv_line: LineSpan | None = None
    vv_pos: int | None = None
    for idx, ln in enumerate(search_lines):
        if _VV_RE.match(ln.text):
            vv_type = "Công văn"
            vv_line = ln
            vv_pos = idx
            break

    title_search_lines = search_lines[:vv_pos] if vv_pos is not None else search_lines
    for ln in title_search_lines:
        up = ln.ascii_upper
        if not up or "CONG HOA" in up or "DOC LAP" in up:
            continue
        # Require ALL-CAPS heading prefix when matching inline heading so mixed-case prose ("Dự án cầu...") isn't misclassified
        stripped = ln.text.strip()
        for type_up, cname in canonical_by_upper.items():
            tok_count = len(type_up.split())
            head_tokens = " ".join(stripped.split()[:tok_count])
            is_all_caps_head = bool(head_tokens) and head_tokens == head_tokens.upper()
            if up == type_up or (is_all_caps_head and up.startswith(type_up + " ")):
                if up == type_up and not is_all_caps_head and tok_count <= 2:
                    continue
                title_type = cname
                title_line = ln
                title_fuzzy_score = 100.0
                title_rule = "title_exact_or_prefix"
                break
        if title_type:
            break

    # 2b. English / international headings (Minutes of Meeting, Notice, Report, Contract, Letter)
    if title_type is None:
        for ln in title_search_lines:
            up = ln.ascii_upper
            if not up or up.startswith(("OUR REF", "YOUR REF", "TO:", "ATTN:", "DATE:", "SUBJECT:", "RE:")):
                continue
            for heading_up, en_cname in _EN_HEADING_TYPES:
                if up == heading_up or up.startswith(heading_up + ":") or up.startswith(heading_up + " /") or up.startswith(heading_up + " -"):
                    title_type = en_cname
                    title_line = ln
                    title_fuzzy_score = 100.0
                    title_rule = "en_title_heading"
                    break
            if title_type:
                break

    # 2c. Technical standard / norm cover page headings (Vietnamese, Chinese, English)
    if title_type is None:
        for ln in title_search_lines:
            up = ln.ascii_upper
            raw_ln = (ln.text or "").strip()
            if not raw_ln or "CONG HOA XA HOI" in up or "DOC LAP" in up:
                continue
            if up.startswith(("QUY CHUAN KY THUAT", "QUY CHUAN QUOC GIA")):
                title_type = "Quy chuẩn"
                title_line = ln
                title_fuzzy_score = 100.0
                title_rule = "standard_cover_heading"
                break
            if (
                up.startswith(
                    (
                        "TIEU CHUAN CONG NGHIEP",
                        "TIEU CHUAN QUOC GIA",
                        "TIEU CHUAN KY THUAT",
                        "TIEU CHUAN CO SO",
                        "TIEU CHUAN NGANH",
                        "QUY PHAM THIET KE",
                        "QUY PHAM THI CONG",
                        "QUY PHAM NGHIEM THU",
                        "QUY PHAM KHAO SAT",
                        "CODE FOR DESIGN",
                        "CODE FOR CONSTRUCTION",
                        "STANDARD FOR DESIGN",
                        "STANDARD FOR CONSTRUCTION",
                        "TECHNICAL CODE FOR",
                        "DESIGN SPECIFICATION FOR",
                    )
                )
                or "TIEU CHUAN CONG NGHIEP" in up
                or any(
                    zh in raw_ln
                    for zh in (
                        "中华人民共和国行业标准",
                        "中华人民共和国国家标准",
                        "企业标准",
                        "设计规范",
                        "施工规范",
                        "验收标准",
                        "技术规范",
                    )
                )
            ):
                title_type = "Tiêu chuẩn"
                title_line = ln
                title_fuzzy_score = 100.0
                title_rule = "standard_cover_heading"
                break

    # Fuzzy fallback for OCR-corrupted standalone heading lines (short lines, not Kính gửi / Số)
    if title_type is None:
        for ln in title_search_lines:
            up = ln.ascii_upper
            if (
                not up
                or len(up) > 65
                or up.startswith(("SO:", "SO ", "KINH GUI", "CONG HOA", "DOC LAP"))
            ):
                continue
            for type_up, cname in canonical_by_upper.items():
                score = float(fuzz.ratio(up, type_up))
                if score >= scorer.config.fuzzy_suggest_min and score > title_fuzzy_score:
                    title_type = cname
                    title_line = ln
                    title_fuzzy_score = score
                    title_rule = "title_fuzzy"

    # 3. Clue from summary / "V/v:" (Công văn without standard heading)
    if vv_type is None and summary_text:
        sum_up = to_matching_upper(summary_text)
        if sum_up.startswith(("VE VIEC", "V/V")):
            vv_type = "Công văn"
        else:
            for type_up, cname in canonical_by_upper.items():
                if sum_up.startswith(type_up + " "):
                    vv_type = cname
                    break

    # 4. Reconcile signals and detect conflict
    has_conflict = False
    chosen_type: str | None = None
    chosen_line: LineSpan | None = title_line or vv_line or (search_lines[0] if search_lines else None)
    rule_name = "none"
    struct_conf = 0.0
    rule_conf = 0.0
    dict_conf = 0.0

    if suffix_type and title_type and suffix_type != title_type:
        # Conflict between doc number code and title heading -> REVIEW_REQUIRED
        has_conflict = True
        chosen_type = title_type
        rule_name = f"conflict_suffix({suffix_type})_vs_title({title_type})"
        struct_conf = 0.55
        rule_conf = 0.40
        dict_conf = title_fuzzy_score / 100.0
    elif title_type:
        chosen_type = title_type
        tier = scorer.evaluate_fuzzy_tier(title_fuzzy_score)
        if suffix_type == title_type:
            rule_name = f"{title_rule}+suffix_corroborated"
            struct_conf = 0.98
            rule_conf = 0.98
            dict_conf = 1.0
        else:
            rule_name = title_rule
            struct_conf = 0.92 if tier == FuzzyMatchTier.STRONG else 0.78
            rule_conf = 0.90 if tier == FuzzyMatchTier.STRONG else 0.78
            dict_conf = title_fuzzy_score / 100.0
    elif suffix_type:
        chosen_type = suffix_type
        rule_name = "doc_number_suffix"
        struct_conf = 0.88
        rule_conf = 0.92
        dict_conf = 0.95
    elif vv_type:
        # Công văn không có tiêu đề chuẩn nhưng có V/v: / Về việc
        chosen_type = vv_type
        rule_name = "cong_van_vv_pattern"
        struct_conf = 0.85
        rule_conf = 0.86
        dict_conf = 0.90
    else:
        p1_all_up = to_matching_upper(" ".join(ln.text for ln in search_lines))
        if (
            any(tok in p1_all_up for tok in ("OUR REF", "LETTER NO", "REF:", "REF.:"))
            and any(tok in p1_all_up for tok in ("SUBJECT:", "RE:", "TO:", "ATTN:", "DEAR "))
        ):
            chosen_type = "Letter"
            rule_name = "en_correspondence_letter_pattern"
            struct_conf = 0.86
            rule_conf = 0.88
            dict_conf = 0.90

    if chosen_type is None:
        src = layout.page_sources.get(1, TextSource.UNKNOWN)
        return (
            FieldTrace(
                field_name="doc_type",
                raw_extracted_value=None,
                normalized_value=None,
                current_value=None,
                source_page=1,
                confidence_score=0.0,
                confidence_breakdown=scorer.build_breakdown(
                    text_source=src,
                    ocr_confidence=None,
                    structure_confidence=0.0,
                    rule_confidence=0.0,
                    dictionary_fuzzy_confidence=0.0,
                ),
                extraction_method=ExtractionMethod.DICTIONARY,
                extraction_rule="none",
                text_source=src,
                review_status=ReviewStatus.REVIEW_REQUIRED,
            ),
            False,
        )

    src = chosen_line.text_source if chosen_line else layout.page_sources.get(1, TextSource.UNKNOWN)
    ocr_c = chosen_line.ocr_confidence if chosen_line else None
    breakdown = scorer.build_breakdown(
        text_source=src,
        ocr_confidence=ocr_c,
        structure_confidence=struct_conf,
        rule_confidence=rule_conf,
        dictionary_fuzzy_confidence=dict_conf,
    )
    review_status = scorer.classify_confidence(
        breakdown.combined_confidence,
        has_blocking_warning=has_conflict,
    )

    raw_display = chosen_line.text if (title_line is chosen_line and title_line is not None) else chosen_type
    return (
        FieldTrace(
            field_name="doc_type",
            raw_extracted_value=raw_display,
            normalized_value=chosen_type,
            current_value=chosen_type,
            source_page=chosen_line.page_number if chosen_line else 1,
            bbox=chosen_line.bbox if chosen_line else None,
            confidence_score=breakdown.combined_confidence,
            confidence_breakdown=breakdown,
            extraction_method=ExtractionMethod.DICTIONARY,
            extraction_rule=rule_name,
            text_source=src,
            review_status=review_status,
        ),
        has_conflict,
    )


# ---------------------------------------------------------------------------
# v1.2.2: Hồ sơ dự thầu / Năng lực nhà thầu
# ---------------------------------------------------------------------------
BID_DOC_TYPE = "Hồ sơ dự thầu"


def detect_bid_dossier(file_path: Path | str | None, page1_text: str | None) -> str | None:
    """Return the detection reason (`bid_form_phrase` / `bid_folder`) or None for normal documents."""
    if is_bid_form_text(page1_text):
        return "bid_form_phrase"
    if file_path:
        parts = Path(str(file_path)).parts[:-1]
        if any(is_bid_folder_segment(seg) for seg in parts):
            return "bid_folder"
    return None


def _blank_field_trace(
    field_name: str,
    source: TextSource,
    scorer: ConfidenceScorer,
    rule: str,
) -> FieldTrace:
    return FieldTrace(
        field_name=field_name,
        raw_extracted_value=None,
        normalized_value=None,
        current_value=None,
        source_page=1,
        confidence_score=0.0,
        confidence_breakdown=scorer.build_breakdown(
            text_source=source,
            ocr_confidence=None,
            structure_confidence=0.0,
            rule_confidence=0.0,
            dictionary_fuzzy_confidence=0.0,
        ),
        extraction_method=ExtractionMethod.DICTIONARY,
        extraction_rule=rule,
        text_source=source,
        review_status=ReviewStatus.NEEDS_REVIEW,
    )


def apply_bid_dossier_override(
    result: ExtractionResult,
    *,
    file_path: Path | str | None,
    page1_text: str | None,
    scorer: ConfidenceScorer | None = None,
) -> tuple[ExtractionResult, bool]:
    """Tag bid / contractor-capability documents as `Hồ sơ dự thầu` and drop weak number/date guesses.

    - Form headings (Đơn dự thầu, Bằng tốt nghiệp, Sơ yếu lý lịch...) -> doc_number & issue_date cleared
      (they are birth years / equipment specs, never an official letter number or date).
    - Files under HSMT/HSDT trees keep a strong administrative header (valid hyphenated doc number AND date),
      otherwise are tagged as bid dossier and only strong values survive.
    """
    scorer = scorer or ConfidenceScorer()
    if result.review_status == ReviewStatus.SKIPPED_NON_TEXT:
        return result, False
    reason = detect_bid_dossier(file_path, page1_text)
    if reason is None:
        return result, False

    dn_ok, dn_score = is_valid_doc_number_structure(result.doc_number)
    strong_number = bool(result.doc_number) and dn_ok and dn_score >= 0.90
    date_trace = result.field_traces.get("issue_date")
    strong_date = bool(result.issue_date) and (
        (date_trace is None and strong_number)
        or (
            date_trace is not None
            and (
                date_trace.text_source == TextSource.AI_VISION
                or str(date_trace.extraction_rule or "") == "regex_vn_date_full_with_place"
            )
        )
    )
    if reason == "bid_folder" and strong_number and strong_date:
        return result, False

    src = TextSource.UNKNOWN
    if reason == "bid_form_phrase":
        keep_number = keep_date = False
    else:
        keep_number = strong_number
        keep_date = strong_date

    if not keep_number and (result.doc_number or result.doc_number_normalized):
        result.doc_number = None
        result.doc_number_normalized = None
        result.field_traces["doc_number"] = _blank_field_trace(
            "doc_number", src, scorer, f"bid_dossier_cleared({reason})"
        )
    if not keep_date and (result.issue_date or result.issue_date_raw):
        result.issue_date = None
        result.issue_date_raw = None
        result.field_traces["issue_date"] = _blank_field_trace(
            "issue_date", src, scorer, f"bid_dossier_cleared({reason})"
        )

    old_doc_type = result.doc_type
    result.doc_type = BID_DOC_TYPE
    breakdown = scorer.build_breakdown(
        text_source=src,
        ocr_confidence=None,
        structure_confidence=0.92,
        rule_confidence=0.92,
        dictionary_fuzzy_confidence=0.92,
    )
    result.field_traces["doc_type"] = FieldTrace(
        field_name="doc_type",
        raw_extracted_value=BID_DOC_TYPE,
        normalized_value=BID_DOC_TYPE,
        current_value=BID_DOC_TYPE,
        source_page=1,
        confidence_score=breakdown.combined_confidence,
        confidence_breakdown=breakdown,
        extraction_method=ExtractionMethod.DICTIONARY,
        extraction_rule=f"bid_dossier_{reason}",
        text_source=src,
        review_status=ReviewStatus.AUTO_VERIFIED,
    )
    if BID_DOC_TYPE not in result.keywords:
        result.keywords = [BID_DOC_TYPE, *[k for k in result.keywords if k != old_doc_type]]
    return result, True
