"""Signer and signer title extractor (Người ký & Chức vụ người ký)."""

from __future__ import annotations

import re

from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import ExtractionMethod, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import FieldTrace, PageTextBlock
from pdf_doc_manager.infrastructure.extraction.layout_zones import (
    DocumentLayout,
    LineSpan,
    group_blocks_into_visual_lines,
    merge_bboxes,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    normalize_inline_whitespace,
    to_matching_upper,
)

# Examples: "Thứ trưởng: Nguyễn Văn An", "KT. BỘ TRƯỞNG\nTHỨ TRƯỞNG\nNguyễn Văn An", "Bộ trưởng: Trần Minh Tuấn"
_INLINE_SIGNER_RE = re.compile(
    r"^\s*((?:KT\.|TL\.|TUQ\.|TM\.|Q\.)?\s*(?:Bộ trưởng|Thứ trưởng|Chủ tịch|Phó Chủ tịch|Giám đốc|Phó Giám đốc|Cục trưởng|Phó Cục trưởng|Tổng Giám đốc|Phó Tổng Giám đốc|Trưởng ban|Phó Trưởng ban|Chánh Văn phòng|Phó Chánh Văn phòng)[^:\n]{0,40})\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)

# Authority delegation prefixes such as "TM. ỦY BAN NHÂN DÂN", "KT. CHÁNH VĂN PHÒNG", "TL. CHỦ TỊCH"
_AUTHORITY_LINE_RE = re.compile(
    r"^(?:TM|KT|TL|TUQ|Q|PP)\.?\s*(?:UY BAN NHAN DAN|UBND|HOI DONG NHAN DAN|HDND|CHU TICH|BO TRUONG|GIAM DOC|TONG GIAM DOC|CHANH VAN PHONG|TRUONG BAN|CUC TRUONG|BAN QUAN LY|CHU NHIEM|VIEN TRUONG)\b",
    re.IGNORECASE,
)

# Direct or delegated official titles appearing above signer name
_TITLE_ONLY_RE = re.compile(
    r"^(?:(?:KT|TL|TUQ|TM|Q)\.\s*)?(?:PHO\s+)?(?:BO TRUONG|THU TRUONG|CHU TICH|GIAM DOC|CUC TRUONG|TONG GIAM DOC|TRUONG BAN|CHANH VAN PHONG|TRUONG PHONG|CHU NHIEM|VIEN TRUONG|TONG BIEN TAP|HIEU TRUONG)\b",
    re.IGNORECASE,
)

_PERSON_NAME_RE = re.compile(
    r"^[A-ZĐÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ]"
    r"[a-zđàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]+"
    r"(?:\s+[A-ZĐÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ]"
    r"[a-zđàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]+){1,4}$"
)

_NOI_NHAN_ITEM_RE = re.compile(r"^\s*(?:-|•|Nơi nhận|Noi nhan|Như trên|Nhu tren|Lưu:|Luu:)", re.IGNORECASE)
_STOP_SIGNATURE_SCAN_RE = re.compile(
    r"^(?:KY BOI|NGUOI KY|THOI GIAN KY|NGAY KY|CHU KY SO|SIGNED BY|DIGITALLY SIGNED|PHU LUC)\b",
    re.IGNORECASE,
)

_SIGNER_AUTHORITY_CUE_RE = re.compile(
    r"(?:KT\.\s*(?:GIAM DOC|CHU TICH|BO TRUONG|CUC TRUONG|TONG GIAM DOC|CHANH VAN PHONG|TRUONG BAN)|"
    r"TM\.\s*(?:UY BAN|UBND|HOI DONG)|"
    r"TL\.\s*(?:CHU TICH|GIAM DOC|BO TRUONG)|"
    r"TUQ\.|"
    r"(?:PHO\s+)?(?:GIAM DOC|TONG GIAM DOC|CHU TICH|CHANH VAN PHONG|TRUONG BAN|CUC TRUONG|BO TRUONG|THU TRUONG)\b|"
    r"\bNOI NHAN\b|"
    r"\b(?:YOURS\s+(?:FAITHFULLY|SINCERELY)|SINCERELY|BEST\s+REGARDS|KIND\s+REGARDS|FOR\s+AND\s+ON\s+BEHALF\s+OF)\b|"
    r"\b(?:PROJECT\s+DIRECTOR|DEPUTY\s+PROJECT\s+DIRECTOR|TEAM\s+LEADER|CHIEF\s+RESIDENT\s+ENGINEER|"
    r"RESIDENT\s+ENGINEER|GENERAL\s+DIRECTOR|DEPUTY\s+GENERAL\s+DIRECTOR|MANAGING\s+DIRECTOR|"
    r"PROJECT\s+MANAGER|CONTRACT\s+MANAGER)\b)",
    re.IGNORECASE,
)

_EN_CLOSING_RE = re.compile(
    r"^\s*(?:Yours\s+(?:faithfully|sincerely)|Sincerely|Best\s+regards|Kind\s+regards|"
    r"Respectfully\s+yours|With\s+best\s+regards|For\s+and\s+on\s+behalf\s+of\b)\b",
    re.IGNORECASE,
)
_EN_TITLE_RE = re.compile(
    r"\b(?:(?:Deputy\s+)?Project\s+Director|(?:Deputy\s+)?Team\s+Leader|"
    r"Chief\s+Resident\s+Engineer|Resident\s+Engineer|"
    r"(?:Deputy\s+)?General\s+Director|Managing\s+Director|"
    r"Project\s+Manager|Contract\s+Manager|Construction\s+Manager|Employer'?s\s+Representative)\b",
    re.IGNORECASE,
)
_EN_INLINE_TITLE_RE = re.compile(
    r"^\s*((?:Deputy\s+)?(?:Project\s+Director|Team\s+Leader|General\s+Director)|"
    r"Chief\s+Resident\s+Engineer|Resident\s+Engineer|Managing\s+Director|Project\s+Manager|Contract\s+Manager)"
    r"\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)
_EN_PERSON_NAME_RE = re.compile(
    r"^(?:(?:Mr|Ms|Mrs|Dr|Prof|Eng)\.?\s+)?"
    r"[A-ZĐÀ-Ỹ][A-Za-zÀ-ỹ\.\-']+(?:\s+[A-ZĐÀ-Ỹ][A-Za-zÀ-ỹ\.\-']+){1,4}$"
)
_EN_NON_NAME_TERMS: tuple[str, ...] = (
    "YOURS FAITHFULLY",
    "YOURS SINCERELY",
    "SINCERELY",
    "BEST REGARDS",
    "KIND REGARDS",
    "JOINT VENTURE",
    "PROJECT MANAGEMENT",
    "MINISTRY OF",
    "DEPARTMENT OF",
    "CONSULTING",
    "ENGINEERING",
    "CORPORATION",
    "COMPANY LIMITED",
    "COPY TO",
    "DISTRIBUTION",
    "ENCLOSURE",
    "ATTACHED",
)


def has_signer_authority_cue(text: str | None) -> bool:
    """Return True if text contains Vietnamese signature authority/title or Nơi nhận cues."""
    up = to_matching_upper(text or "")
    if not up:
        return False
    return bool(_SIGNER_AUTHORITY_CUE_RE.search(up))


def _extract_signer_from_right_footer_blocks(
    layout: DocumentLayout,
    last_page: int,
) -> tuple[str | None, str | None, list[str], LineSpan | None]:
    """Use 2D coordinates on last page to isolate right-hand signature block beside left-hand Nơi nhận."""
    blocks = layout.page_blocks.get(last_page, [])
    pw, ph = layout.page_dimensions.get(last_page, (0.0, 0.0))
    if not blocks or pw <= 0 or ph <= 0:
        return None, None, [], None

    footer_y_min = 0.55 * ph
    anchor_ys: list[float] = []
    for ln in layout.lines:
        if ln.page_number != last_page or ln.bbox is None:
            continue
        if ln.ascii_upper.startswith(("NOI NHAN", "NƠI NHẬN")) or _AUTHORITY_LINE_RE.match(
            ln.ascii_upper
        ) or _TITLE_ONLY_RE.match(ln.ascii_upper):
            anchor_ys.append(ln.bbox.y0)
    if anchor_ys:
        # On short final pages (page >= 2), Nơi nhận / title stack often sits in the upper half.
        min_floor = 0.08 * ph if last_page > 1 else 0.40 * ph
        footer_y_min = max(min_floor, min(anchor_ys) - 0.04 * ph)
    elif last_page > 1:
        # Short multi-page Công văn back page without lower-half blocks: inspect upper signature region too
        has_lower = any(b.bbox is not None and b.bbox.y0 >= 0.55 * ph for b in blocks)
        if not has_lower:
            footer_y_min = 0.08 * ph

    right_blocks: list[PageTextBlock] = [
        b
        for b in blocks
        if b.bbox is not None
        and b.bbox.y0 >= footer_y_min
        and b.bbox.x0 >= 0.46 * pw
        and any(ch.isalpha() for ch in (b.text or ""))
    ]
    if not right_blocks:
        return None, None, [], None

    vlines = group_blocks_into_visual_lines(right_blocks, ph)
    right_spans: list[LineSpan] = []
    page_src = layout.page_sources.get(last_page, TextSource.OCR)
    for idx, seg in enumerate(vlines):
        # Drop isolated low-confidence stamp noise like 'cảng' (single token below 0.40 conf)
        filtered_seg = [
            b for b in seg
            if not (len(seg) == 1 and b.confidence < 0.40)
        ]
        if not filtered_seg:
            continue
        txt = normalize_inline_whitespace(" ".join(b.text.strip() for b in filtered_seg if b.text.strip()))
        if not txt:
            continue
        up = to_matching_upper(txt)
        if _STOP_SIGNATURE_SCAN_RE.match(up):
            continue
        confs = [b.confidence for b in filtered_seg if b.confidence > 0]
        mean_c = round(sum(confs) / len(confs), 4) if confs else None
        right_spans.append(
            LineSpan(
                page_number=last_page,
                line_index=idx,
                text=txt,
                ascii_upper=up,
                text_source=page_src,
                ocr_confidence=mean_c,
                bbox=merge_bboxes(
                    [b.bbox for b in filtered_seg if b.bbox is not None],
                    page_width=pw,
                    page_height=ph,
                ),
                blocks=filtered_seg,
                page_width=pw,
                page_height=ph,
            )
        )

    return _match_stacked_title_and_name(right_spans)


def _looks_like_en_person_name(text: str) -> bool:
    clean = normalize_inline_whitespace(text).strip(" .;,:-")
    if not clean or len(clean) < 4 or any(ch.isdigit() for ch in clean):
        return False
    up = to_matching_upper(clean)
    if _EN_TITLE_RE.search(clean) or _EN_CLOSING_RE.match(clean):
        return False
    if any(bad in up for bad in _EN_NON_NAME_TERMS):
        return False
    return bool(_EN_PERSON_NAME_RE.match(clean))


def _extract_english_signer(
    candidates: list[LineSpan],
) -> tuple[str | None, str | None, list[str], LineSpan | None, str]:
    """Extract international signer (e.g. 'Yours faithfully, \\n John M. Smith \\n Team Leader')."""
    filtered: list[LineSpan] = []
    for ln in candidates:
        up = ln.ascii_upper
        if _STOP_SIGNATURE_SCAN_RE.match(up) or re.match(r"^(?:CC|COPY\s+TO|ENCL|DISTRIBUTION)\b", up):
            break
        filtered.append(ln)

    # 1. Explicit inline "Title: Name"
    for ln in reversed(filtered):
        m_in = _EN_INLINE_TITLE_RE.match(ln.text)
        if m_in:
            t_cand = normalize_inline_whitespace(m_in.group(1))
            n_cand = normalize_inline_whitespace(m_in.group(2)).strip(" .;,")
            if _looks_like_en_person_name(n_cand):
                return t_cand, n_cand, [t_cand], ln, "en_inline_title_name"

    # 2. Anchor from complimentary closing ("Yours faithfully,", "Sincerely,") -> Name -> Title
    for idx, ln in enumerate(filtered):
        if not _EN_CLOSING_RE.match(ln.text):
            continue
        name_ln: LineSpan | None = None
        title_str: str | None = None
        for look in range(idx + 1, min(idx + 6, len(filtered))):
            nxt = filtered[look]
            nxt_clean = normalize_inline_whitespace(nxt.text).strip(" .;,")
            if not nxt_clean or nxt_clean.lower() in ("(signed)", "signed"):
                continue
            m_title = _EN_TITLE_RE.search(nxt_clean)
            if m_title and name_ln is None:
                title_str = nxt_clean
                continue
            if _looks_like_en_person_name(nxt_clean) and name_ln is None:
                name_ln = nxt
                continue
            if m_title and name_ln is not None:
                title_str = nxt_clean
                break
        if name_ln is not None and title_str is not None:
            return title_str, normalize_inline_whitespace(name_ln.text).strip(" .;,"), [title_str], name_ln, "en_closing_name_title"
        if name_ln is not None:
            return None, normalize_inline_whitespace(name_ln.text).strip(" .;,"), [], name_ln, "en_closing_name_only"

    # 3. Title line paired with adjacent person name (Name above Title or Title above Name)
    for idx, ln in enumerate(filtered):
        m_title = _EN_TITLE_RE.search(ln.text)
        if not m_title:
            continue
        title_clean = normalize_inline_whitespace(ln.text).strip(" .;,:")
        # Prefer name right above title (standard English layout) or right below
        for nb_idx in (idx - 1, idx + 1, idx - 2, idx + 2):
            if 0 <= nb_idx < len(filtered):
                cand = filtered[nb_idx]
                cand_clean = normalize_inline_whitespace(cand.text).strip(" .;,:")
                if _looks_like_en_person_name(cand_clean):
                    return title_clean, cand_clean, [title_clean], cand, "en_title_adjacent_name"

    return None, None, [], None, "none"


def _match_stacked_title_and_name(
    spans: list[LineSpan],
) -> tuple[str | None, str | None, list[str], LineSpan | None]:
    """Match authority/role title stack followed by person name."""
    for idx, ln in enumerate(spans):
        up = ln.ascii_upper
        if not (_AUTHORITY_LINE_RE.match(up) or _TITLE_ONLY_RE.match(up)):
            continue
        title_stack: list[str] = [ln.text]
        role_lines: list[str] = [ln.text] if _TITLE_ONLY_RE.match(up) else []
        for look in range(idx + 1, min(idx + 6, len(spans))):
            nxt = spans[look]
            nxt_up = nxt.ascii_upper
            nxt_clean = normalize_inline_whitespace(nxt.text).strip(" .;,:")
            if _STOP_SIGNATURE_SCAN_RE.match(nxt_up):
                break
            if _AUTHORITY_LINE_RE.match(nxt_up) or _TITLE_ONLY_RE.match(nxt_up):
                title_stack.append(nxt.text)
                if _TITLE_ONLY_RE.match(nxt_up):
                    role_lines.append(nxt.text)
                continue
            if "(Ký" in nxt_clean or "đã ký" in nxt_clean.lower():
                continue
            if _PERSON_NAME_RE.match(nxt_clean):
                # Prefer direct role title (e.g. 'PHÓ CHÁNH VĂN PHÒNG', 'CHỦ TỊCH'), falling back to top stack item
                direct_title = role_lines[-1] if role_lines else title_stack[-1]
                return direct_title, nxt_clean, title_stack, nxt
    return None, None, [], None


def extract_signer(
    layout: DocumentLayout,
    scorer: ConfidenceScorer | None = None,
) -> tuple[FieldTrace, str | None]:
    """Extract signer full name and title from the document footer zone (isolating right signature block)."""
    scorer = scorer or ConfidenceScorer()
    last_page = max(layout.page_sources.keys(), default=(layout.pages_count or 1))

    signer_name: str | None = None
    signer_title: str | None = None
    title_stack: list[str] = []
    matched_line: LineSpan | None = None
    rule_name = "none"
    struct_conf = 0.0
    rule_conf = 0.0

    # Mode A: Coordinate-aware right-footer extraction (ideal when OCR/PDF blocks exist alongside Nơi nhận)
    r_title, r_name, r_stack, r_line = _extract_signer_from_right_footer_blocks(
        layout, last_page
    )
    if r_name and r_line is not None:
        signer_title = r_title
        signer_name = r_name
        title_stack = r_stack
        matched_line = r_line
        rule_name = "right_footer_block_signature"
        struct_conf = 0.92
        rule_conf = 0.90

    # Mode B: Line-order footer scan (handles PDF_TEXT / text-only layouts where signature appears after Nơi nhận)
    if signer_name is None:
        candidates = layout.footer_lines or layout.lines[-24:]
        filtered: list[LineSpan] = []
        in_noi_nhan = False
        in_signature_block = False
        for ln in candidates:
            up = ln.ascii_upper
            if _STOP_SIGNATURE_SCAN_RE.match(up):
                break
            if up.startswith(("NOI NHAN", "NƠI NHẬN")):
                in_noi_nhan = True
                in_signature_block = False
                continue
            if _AUTHORITY_LINE_RE.match(up) or _TITLE_ONLY_RE.match(up) or _INLINE_SIGNER_RE.match(ln.text):
                in_noi_nhan = False
                in_signature_block = True
                filtered.append(ln)
                continue
            if in_signature_block:
                filtered.append(ln)
                continue
            if in_noi_nhan or _NOI_NHAN_ITEM_RE.match(ln.text):
                continue
            filtered.append(ln)

        # 1. Check inline "Chức vụ: Họ và tên"
        for ln in reversed(filtered):
            m = _INLINE_SIGNER_RE.match(ln.text)
            if m:
                title_cand = normalize_inline_whitespace(m.group(1))
                name_cand = normalize_inline_whitespace(m.group(2)).strip(" .;,")
                if 2 <= len(name_cand.split()) <= 6:
                    signer_title = title_cand
                    signer_name = name_cand
                    title_stack = [title_cand]
                    matched_line = ln
                    rule_name = "inline_title_colon_name"
                    struct_conf = 0.94
                    rule_conf = 0.94
                    break

        # 2. Check stacked title block followed by person name
        if signer_name is None:
            s_title, s_name, s_stack, s_line = _match_stacked_title_and_name(filtered)
            if s_name and s_line is not None:
                signer_title = s_title
                signer_name = s_name
                title_stack = s_stack
                matched_line = s_line
                rule_name = "stacked_title_and_name"
                struct_conf = 0.92
                rule_conf = 0.90

        # 3. Check English / international correspondence signature block
        if signer_name is None:
            e_title, e_name, e_stack, e_line, e_rule = _extract_english_signer(candidates)
            if e_name and e_line is not None:
                signer_title = e_title
                signer_name = e_name
                title_stack = e_stack
                matched_line = e_line
                rule_name = e_rule
                struct_conf = 0.90
                rule_conf = 0.90

    if signer_name is None or matched_line is None:
        src = layout.page_sources.get(last_page, TextSource.UNKNOWN)
        return (
            FieldTrace(
                field_name="signer_name",
                raw_extracted_value=None,
                normalized_value=None,
                current_value=None,
                source_page=last_page,
                confidence_score=0.0,
                confidence_breakdown=scorer.build_breakdown(
                    text_source=src,
                    ocr_confidence=None,
                    structure_confidence=0.0,
                    rule_confidence=0.0,
                    dictionary_fuzzy_confidence=0.0,
                ),
                extraction_method=ExtractionMethod.LAYOUT_ZONE,
                extraction_rule="none",
                text_source=src,
                review_status=ReviewStatus.NEEDS_REVIEW,
            ),
            None,
        )

    breakdown = scorer.build_breakdown(
        text_source=matched_line.text_source,
        ocr_confidence=matched_line.ocr_confidence,
        structure_confidence=struct_conf,
        rule_confidence=rule_conf,
        dictionary_fuzzy_confidence=0.90 if signer_title else 0.70,
    )
    status = scorer.classify_confidence(breakdown.combined_confidence)
    candidates_info = (
        [{"title_stack": " / ".join(title_stack), "signer_title": signer_title, "signer_name": signer_name}]
        if title_stack
        else []
    )

    return (
        FieldTrace(
            field_name="signer_name",
            raw_extracted_value=signer_name,
            normalized_value=signer_name,
            current_value=signer_name,
            source_page=matched_line.page_number,
            bbox=matched_line.bbox,
            confidence_score=breakdown.combined_confidence,
            confidence_breakdown=breakdown,
            extraction_method=ExtractionMethod.LAYOUT_ZONE,
            extraction_rule=rule_name,
            text_source=matched_line.text_source,
            review_status=status,
            candidates=candidates_info,
        ),
        signer_title,
    )
