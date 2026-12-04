"""Strict extractor for 'Kính gửi' (opening recipients only; NEVER extracts 'Nơi nhận')."""

from __future__ import annotations

import re

from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import ExtractionMethod, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import BoundingBox, FieldTrace, PageTextBlock
from pdf_doc_manager.infrastructure.extraction.layout_zones import (
    DocumentLayout,
    LineSpan,
    merge_bboxes,
    split_visual_line_columns,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    normalize_whitespace_preserve_lines,
    to_matching_lower,
)

# Match opening "Kính gửi:" including minor OCR accent drops, or English "To:" / "Attn:" / "Attention:"
_KINH_GUI_START_RE = re.compile(
    r"^\s*(K[iíìỉĩị]nh\s+g[uửưữựúùủũụ]i)\s*[:\.\-]?\s*(.*)$",
    re.IGNORECASE,
)
_EN_RECIPIENT_START_RE = re.compile(
    r"^\s*(To|Attn\.?|Attention)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_EN_ATTN_CONT_RE = re.compile(
    r"^\s*(?:Attn\.?|Attention)\s*:\s*\S+",
    re.IGNORECASE,
)

# Clear structural boundaries that mark the end of the opening recipients block
_BODY_OPENER_RE = re.compile(
    r"^(?:"
    r"C[ăa]n\s+c[ứu]\b|"
    r"Th[ựư]c\s+hi[ệe]n\b|"
    r"Theo\s+đ[ềe]\s+ngh[ịi]\b|"
    r"X[ée]t\s+(?:đ[ềe]\s+ngh[ịi]|t[ờo]\s+tr[ìi]nh|c[ôo]ng\s+v[ăa]n)\b|"
    r"Sau\s+khi\s+xem\s+x[ée]t\b|"
    r"Tr[êe]n\s+c[ơo]\s+s[ởo]\b|"
    r"V[ềe]\s+vi[ệe]c\b|"
    r"V/v\b|"
    r"Đi[ềe]u\s+1\b|"
    r"N[ơo]i\s+nh[ậa]n\b|"
    r"1\.\s|"
    r"I\.\s|"
    r"QUY[ẾE]T\s+Đ[ỊI]NH\s*[:\.]?$|"
    r"Subject\s*:|"
    r"Subj\.?\s*:|"
    r"Re\s*:|"
    r"Dear\b|"
    r"From\s*:|"
    r"Date\s*:|"
    r"Cc\s*:|"
    r"Our\s+Ref|"
    r"Your\s+Ref|"
    r"Ref\.?\s*:|"
    r"With\s+reference\s+to\b|"
    r"We\s+refer\s+to\b|"
    r"Please\s+find\b|"
    r"Pursuant\s+to\b"
    r")",
    re.IGNORECASE,
)

_LIST_ITEM_RE = re.compile(r"^\s*(?:[-+•*]|\d+\)|[a-z]\))\s+")
_ORG_OR_TITLE_HINT_RE = re.compile(
    r"^(?:B[ộo]\s|Th[ủu]\s+t[ưươ]ớng|Ph[óo]\s+Th[ủu]\s+t[ưươ]ớng|V[ăa]n\s+ph[òo]ng|U[ỷy]\s+ban|UBND|S[ởo]\s|C[ụu]c\s|V[ụu]\s|Ban\s|T[ổo]ng\s+c[ôo]ng\s+ty|C[ôo]ng\s+ty|H[ộo]i\s+đ[ồo]ng|C[áa]c\s+(?:đ[ơo]n|b[ộo]|s[ởo]|c[ơo]|t[ổo])|Đ[ơo]n\s+v[ịi]|L[ãa]nh\s+đ[ạa]o|Gi[áa]m\s+đ[ốo]c|Ch[ủu]\s+t[ịi]ch|Chi\s+nh[áa]nh\s|"
    r"Attn\.?\s*:|Attention\s*:|Mr\.?\s|Ms\.?\s|Mrs\.?\s|Dr\.?\s|Eng\.?\s|"
    r"Ministry\s|Project\s|Department\s|Company\b|Corporation\b|Joint\s+Venture\b|Consultant\b|Contractor\b|Employer\b|Engineer\b|PMU\b)",
    re.IGNORECASE,
)

_BODY_PROSE_VERBS_RE = re.compile(
    r"\b(?:tiep tuc|nhan duoc|da nhan|kinh chuyen|de nghi|yeu cau|chi dao|"
    r"co y kien|phuc dap|giao cho|thong nhat|phan cong|trien khai thuc hien|"
    r"bao cao ve viec|thong bao ve viec|kinh bao cao|gui kem|kem theo)\b"
)
_BODY_CITATION_RE = re.compile(
    r"\b(?:cong van so|quyet dinh so|thong bao so|to trinh so|bao cao so|ke hoach so|ngay\s+\d{1,2}/\d{1,2}/\d{4})\b"
)
_STAMP_DASH_NOISE_RE = re.compile(r"^[|\sˆ^~=_—\-.,:;*]+$|^(?:[-•]\s*)?[|\sˆ^~=_—\-]{4,}\s*$")
_STAMP_GARBAGE_CHARS_RE = re.compile(r"[|?ˆ~=`]")


def _looks_like_body_prose_sentence(text: str) -> bool:
    """Detect prose opening sentences (even if starting with an org noun like 'UBND tỉnh tiếp tục...')."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    low = to_matching_lower(cleaned)
    if _BODY_CITATION_RE.search(low):
        return True
    if _BODY_PROSE_VERBS_RE.search(low) and not _LIST_ITEM_RE.match(cleaned):
        return True
    if (
        not _LIST_ITEM_RE.match(cleaned)
        and len(cleaned.split()) >= 10
        and ";" not in cleaned
    ):
        return True
    return False


def _clean_recipient_line_from_blocks(
    ln: LineSpan,
    *,
    is_start_line: bool = False,
) -> tuple[str, list[PageTextBlock], float | None]:
    """Strip right-column incoming-stamp noise on the same horizontal band using block x-coordinates."""
    if not ln.blocks or not ln.page_width or ln.page_width <= 0:
        txt = ln.text.strip()
        if is_start_line and "|" in txt:
            left = txt.split("|", 1)[0].strip()
            return left, [], ln.ocr_confidence
        if _STAMP_GARBAGE_CHARS_RE.search(txt) and re.search(r"[;\.]\s*[-ˆ—=|\s]{3,}$", txt):
            txt = re.sub(r"([;\.])\s*[-ˆ—=|\s]{2,}.*$", r"\1", txt).strip()
        return txt, [], ln.ocr_confidence

    pw = float(ln.page_width)
    segs = split_visual_line_columns(ln.blocks, pw)
    if len(segs) <= 1:
        # Only strip right-margin pure punctuation/dash/noise blocks (never strip Vietnamese words adjacent to recipient text)
        kept = [
            b for b in ln.blocks
            if not (
                b.bbox
                and b.bbox.x0 >= 0.72 * pw
                and not any(ch.isalpha() for ch in (b.text or ""))
                and (b.confidence < 0.70 or _STAMP_DASH_NOISE_RE.match(b.text or ""))
            )
        ]
        if not kept:
            kept = list(ln.blocks)
        if len(kept) == len(ln.blocks):
            confs = [b.confidence for b in kept if b.confidence > 0]
            return ln.text.strip(), kept, (round(sum(confs) / len(confs), 4) if confs else ln.ocr_confidence)
        txt = " ".join(b.text.strip() for b in kept if b.text and b.text.strip())
        # Clean stray noise suffix like 'ˆ -' only at trailing right edge
        txt = re.sub(r"\s*[ˆ|]+\s*[-—\s]*$", "", txt).strip()
        confs = [b.confidence for b in kept if b.confidence > 0]
        return txt, kept, (round(sum(confs) / len(confs), 4) if confs else ln.ocr_confidence)

    # Multiple columns separated by wide horizontal gap: drop right-margin stamp / dash noise
    kept_blocks: list[PageTextBlock] = []
    for idx, seg in enumerate(segs):
        seg_txt = " ".join(b.text.strip() for b in seg if b.text and b.text.strip())
        seg_x0 = min(b.bbox.x0 for b in seg if b.bbox)
        seg_confs = [b.confidence for b in seg if b.confidence > 0]
        seg_mean_c = sum(seg_confs) / len(seg_confs) if seg_confs else 0.0
        if idx > 0 and seg_x0 >= 0.65 * pw and (
            seg_mean_c < 0.72
            or bool(_STAMP_DASH_NOISE_RE.match(seg_txt))
            or bool(_STAMP_GARBAGE_CHARS_RE.search(seg_txt))
        ):
            continue
        # Within kept segment, trim trailing pure-noise non-alpha blocks at right edge (e.g. 'ˆ -' after 'sắt;-')
        clean_seg = list(seg)
        while (
            len(clean_seg) > 1
            and clean_seg[-1].bbox is not None
            and clean_seg[-1].bbox.x0 >= 0.72 * pw
            and not any(ch.isalpha() for ch in (clean_seg[-1].text or ""))
            and (
                clean_seg[-1].confidence < 0.70
                or bool(_STAMP_DASH_NOISE_RE.match(clean_seg[-1].text or ""))
                or bool(_STAMP_GARBAGE_CHARS_RE.search(clean_seg[-1].text or ""))
            )
        ):
            clean_seg.pop()
        kept_blocks.extend(clean_seg)

    if not kept_blocks:
        kept_blocks = segs[0]

    # Guard: if matched blocks came from a different line in raw_text, never corrupt ln.text
    ln_tokens = set(to_matching_lower(ln.text).split())
    blk_tokens = set(to_matching_lower(" ".join(b.text for b in kept_blocks)).split())
    if ln_tokens and blk_tokens and len(ln_tokens & blk_tokens) / len(blk_tokens) < 0.55:
        return ln.text.strip(), [], ln.ocr_confidence

    if len(kept_blocks) == len(ln.blocks):
        txt = ln.text.strip()
    else:
        txt = " ".join(b.text.strip() for b in kept_blocks if b.text and b.text.strip())
        txt = re.sub(r"\s+([,;:.])", r"\1", txt)
        txt = re.sub(r"\s*[ˆ|]+\s*[-—\s]*$", "", txt).strip()

    confs = [b.confidence for b in kept_blocks if b.confidence > 0]
    mean_c = round(sum(confs) / len(confs), 4) if confs else ln.ocr_confidence
    return txt, kept_blocks, mean_c


def extract_recipients_kinh_gui(
    layout: DocumentLayout,
    scorer: ConfidenceScorer | None = None,
) -> tuple[FieldTrace, bool]:
    """Extract verbatim 'Kính gửi' block from opening lines only.

    Rules enforced:
    - Scans ONLY `layout.opening_body_lines` (which strictly stops before 'Nơi nhận').
    - Preserves full content, original order, commas, semicolons, and multi-line items.
    - Never uses 'Nơi nhận' as fallback.
    - Returns `(FieldTrace, end_uncertain)`. If end_uncertain is True -> REVIEW_REQUIRED.
    """
    scorer = scorer or ConfidenceScorer()
    candidates = layout.opening_body_lines

    start_idx: int | None = None
    first_inline = ""
    start_line: LineSpan | None = None
    collected_blocks: list[PageTextBlock] = []
    line_confs: list[float] = []

    is_english_start = False
    for idx, ln in enumerate(candidates):
        m = _KINH_GUI_START_RE.match(ln.text)
        rx_used = _KINH_GUI_START_RE
        if not m:
            m = _EN_RECIPIENT_START_RE.match(ln.text)
            if m:
                rx_used = _EN_RECIPIENT_START_RE
                is_english_start = True
        if m:
            cleaned_start, start_blks, start_conf = _clean_recipient_line_from_blocks(
                ln, is_start_line=True
            )
            m_clean = rx_used.match(cleaned_start)
            start_idx = idx
            first_inline = (m_clean.group(2) if m_clean else m.group(2)).strip()
            start_line = ln
            collected_blocks.extend(start_blks)
            if start_conf is not None:
                line_confs.append(start_conf)
            break

    # No "Kính gửi" found in opening section -> leave empty (valid, never pull Nơi nhận)
    if start_idx is None or start_line is None:
        src = layout.page_sources.get(1, TextSource.UNKNOWN)
        return (
            FieldTrace(
                field_name="recipients_to",
                raw_extracted_value=None,
                normalized_value=None,
                current_value=None,
                source_page=1,
                confidence_score=0.95 if layout.pages_count > 0 else 0.0,
                confidence_breakdown=scorer.build_breakdown(
                    text_source=src,
                    ocr_confidence=None,
                    structure_confidence=0.95,
                    rule_confidence=0.95,
                    dictionary_fuzzy_confidence=0.95,
                ),
                extraction_method=ExtractionMethod.LAYOUT_ZONE,
                extraction_rule="absent_kinh_gui",
                text_source=src,
                review_status=ReviewStatus.AUTO_VERIFIED,
            ),
            False,
        )

    collected_parts: list[str] = []
    if first_inline and not _STAMP_DASH_NOISE_RE.match(first_inline):
        collected_parts.append(first_inline)

    end_uncertain = False
    clean_stop_found = False
    max_extra_lines = 10

    prev_ended_list_sep = (
        first_inline.endswith((",", ";"))
        if first_inline and not _STAMP_DASH_NOISE_RE.match(first_inline)
        else True
    )
    if first_inline.endswith(".") and not first_inline.endswith("..."):
        prev_ended_list_sep = False

    for offset in range(1, max_extra_lines + 1):
        pos = start_idx + offset
        if pos >= len(candidates):
            # Reached end of opening zone without seeing a clear body sentence
            if not collected_parts or not (
                collected_parts[-1].endswith(".") and not prev_ended_list_sep
            ):
                end_uncertain = True
            else:
                clean_stop_found = True
            break

        nxt = candidates[pos]
        raw_nxt = nxt.text.strip()
        if _BODY_OPENER_RE.match(raw_nxt) or _looks_like_body_prose_sentence(raw_nxt):
            clean_stop_found = True
            break
        nxt_clean, nxt_blks, nxt_conf = _clean_recipient_line_from_blocks(nxt)
        nxt_text = nxt_clean.strip()
        if not nxt_text:
            clean_stop_found = True
            break

        if _STAMP_DASH_NOISE_RE.match(nxt_text):
            continue

        if _BODY_OPENER_RE.match(nxt_text) or _looks_like_body_prose_sentence(nxt_text):
            clean_stop_found = True
            break

        is_bullet = bool(_LIST_ITEM_RE.match(nxt_text))
        is_org_line = bool(_ORG_OR_TITLE_HINT_RE.match(nxt_text)) or (
            is_english_start and bool(_EN_ATTN_CONT_RE.match(nxt_text))
        )
        has_bullet_history = any(_LIST_ITEM_RE.match(p) for p in collected_parts)

        # If previous line ended with sentence period '.' stop cleanly unless another bullet follows
        if collected_parts and collected_parts[-1].endswith("."):
            if has_bullet_history and not is_bullet:
                clean_stop_found = True
                break
            if not is_bullet and not is_org_line:
                clean_stop_found = True
                break

        # If previous line did NOT end with ',' / ';' and next line is a long prose sentence -> stop, or flag uncertain if ambiguous
        word_cnt = len(nxt_text.split())
        if not prev_ended_list_sep and not is_bullet and not is_org_line:
            if word_cnt >= 10:
                clean_stop_found = True
                break
            # Short ambiguous line neither clearly a recipient nor a clear sentence
            end_uncertain = True
            break

        collected_parts.append(nxt_text)
        collected_blocks.extend(nxt_blks)
        if nxt_conf is not None:
            line_confs.append(nxt_conf)
        prev_ended_list_sep = nxt_text.endswith((",", ";"))
        if offset == max_extra_lines:
            # Hit line cap without encountering body opener -> uncertain ending
            end_uncertain = True

    if not collected_parts:
        # "Kính gửi:" label found but no recipient text captured
        end_uncertain = True

    raw_block = "\n".join(collected_parts).strip() if collected_parts else None
    norm_block = (
        normalize_whitespace_preserve_lines(raw_block) if raw_block is not None else None
    )

    if end_uncertain:
        struct_conf = 0.55
        rule_conf = 0.50
    elif clean_stop_found:
        struct_conf = 0.96
        rule_conf = 0.96
    else:
        struct_conf = 0.85
        rule_conf = 0.85

    eff_ocr_conf = (
        round(sum(line_confs) / len(line_confs), 4)
        if line_confs and start_line.text_source == TextSource.OCR
        else start_line.ocr_confidence
    )
    tight_bbox: BoundingBox | None = merge_bboxes(
        [b.bbox for b in collected_blocks if b.bbox is not None],
        page_width=start_line.page_width,
        page_height=start_line.page_height,
    ) or start_line.bbox

    breakdown = scorer.build_breakdown(
        text_source=start_line.text_source,
        ocr_confidence=eff_ocr_conf,
        structure_confidence=struct_conf,
        rule_confidence=rule_conf,
        dictionary_fuzzy_confidence=0.92 if raw_block else 0.20,
    )
    status = scorer.classify_confidence(
        breakdown.combined_confidence,
        has_blocking_warning=end_uncertain,
    )

    return (
        FieldTrace(
            field_name="recipients_to",
            raw_extracted_value=raw_block,
            normalized_value=norm_block,
            current_value=raw_block,
            source_page=start_line.page_number,
            bbox=tight_bbox,
            confidence_score=breakdown.combined_confidence,
            confidence_breakdown=breakdown,
            extraction_method=ExtractionMethod.LAYOUT_ZONE,
            extraction_rule=(
                "en_to_attn_uncertain"
                if (is_english_start and end_uncertain)
                else (
                    "en_to_attn_block"
                    if is_english_start
                    else ("kinh_gui_opening_uncertain" if end_uncertain else "kinh_gui_opening_block")
                )
            ),
            text_source=start_line.text_source,
            review_status=status,
        ),
        end_uncertain,
    )
