"""Structured extractor for Vietnamese administrative document issue date (Ngày ban hành)."""

from __future__ import annotations

import re
from datetime import date

from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import ExtractionMethod, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import BoundingBox, FieldTrace
from pdf_doc_manager.infrastructure.extraction.layout_zones import (
    ISSUE_DATE_RIGHT_MIN_X_FRACTION,
    ISSUE_DATE_TOP_MAX_Y_FRACTION,
    DocumentLayout,
    LineSpan,
    group_blocks_into_visual_lines,
    is_incoming_stamp_line,
    is_signature_metadata_line,
    merge_bboxes,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import to_matching_upper

# "ngày 29 tháng 7 năm 2026" or OCR diacritic variants ("ngay", "ngây", "thang", "thảng", "nam", "năm")
_VN_DATE_FULL_RE = re.compile(
    r"((?:ng[àaáảãạâầấ]y\s+)?([0-3]?\d)\s+th[áaàảãạăắằẳẵặâấầẩẫậ]ng\s+([01]?\d)\s+n[ăaằắẵặâầấ]m\s+((?:19|20)\d{2}))",
    re.IGNORECASE,
)

# "ngày 29/07/2026", "29/7/2026", "29-07-2026" (optional "ngày" prefix)
_VN_DATE_SLASH_RE = re.compile(
    r"((?:ng[àaáảãạâ]y\s+)?\b([0-3]?\d)\s*[/\-\.]\s*([01]?\d)\s*[/\-\.]\s*((?:19|20)\d{2})\b)",
    re.IGNORECASE,
)

# OCR handwritten date glue ("ngàycõ5", "ngàycô15", "ngày05", "tháng08", "năm2025")
# Preserves clean space-separated phrases like "ngay 5 thang 3 nam 2026" verbatim.
_OCR_GLUED_NGAY_RE = re.compile(
    r"\b(ng[àaáảãạâầấ]y)(?:[\._\-]+|[cCdDsS][oôốồổỗộơớờởỡợõóòỏọ0O]?|[oôốồổỗộơớờởỡợõ0O])?(\d{1,2})(?=\b|\s|[/\-\.])",
    re.IGNORECASE,
)
_OCR_GLUED_THANG_RE = re.compile(
    r"\b(th[áaàảãạăắằẳẵặâấầẩẫậ]ng)(?:[\._\-]+|[cCdD][oôốồổỗộơớờởỡợõóòỏọ0O]?|[oôốồổỗộơớờởỡợõ0O])?(\d{1,2})(?=\b|\s)",
    re.IGNORECASE,
)
_OCR_GLUED_NAM_RE = re.compile(
    r"\b(n[ăaằắẵặâầấ]m)[\._\-]*((?:19|20)\d{2})\b",
    re.IGNORECASE,
)


def normalize_ocr_date_artifacts(text: str | None) -> str:
    """Repair OCR-glued handwritten date tokens such as 'ngàycõ5 tháng 8 năm 2025' -> 'ngày 5 tháng 8 năm 2025'."""
    if not text:
        return ""
    s = _OCR_GLUED_NGAY_RE.sub(r"\1 \2", text)
    s = _OCR_GLUED_THANG_RE.sub(r"\1 \2", s)
    s = _OCR_GLUED_NAM_RE.sub(r"\1 \2", s)
    return re.sub(r"\s+", " ", s).strip()


def clean_issue_date_raw(raw_text: str | None) -> str | None:
    """Clean OCR noise (e.g. 'ngàycõ5...') from raw date strings while preserving human-readable wording."""
    if not raw_text:
        return None
    cleaned = normalize_ocr_date_artifacts(raw_text)
    cleaned = re.sub(r"[|~`ˆ{}\[\]\\]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,;:-.")
    return cleaned or None

_EN_MONTHS: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_EN_MONTH_ALT = (
    r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
)
# "15 November 2026", "15th November, 2026", "15-Nov-2026", "Date: 15 November 2026"
_EN_DATE_DMY_RE = re.compile(
    rf"((?:Date[d]?\s*[:\-]\s*)?\b([0-3]?\d)(?:st|nd|rd|th)?[\s\-/]+({_EN_MONTH_ALT})[,\s\-/]+((?:19|20)\d{{2}})\b)",
    re.IGNORECASE,
)
# "November 15, 2026", "Nov 15 2026", "Date: November 15, 2026"
_EN_DATE_MDY_RE = re.compile(
    rf"((?:Date[d]?\s*[:\-]\s*)?\b({_EN_MONTH_ALT})\s+([0-3]?\d)(?:st|nd|rd|th)?[,\s]+((?:19|20)\d{{2}})\b)",
    re.IGNORECASE,
)
# "Date: 2026-11-15" or "Date: 15/11/2026"
_EN_DATE_LABELED_ISO_RE = re.compile(
    r"(?:Date[d]?\s*[:\-]\s*)\b((?:19|20)\d{2})[/\-]([01]?\d)[/\-]([0-3]?\d)\b",
    re.IGNORECASE,
)
# Chinese official dates: "2026年3月15日", "2026 年 03 月 15 日", and Hanzi numerals "二〇二六年三月十五日"
_CN_DATE_ARABIC_RE = re.compile(
    r"(((?:19|20)\d{2})\s*年\s*([01]?\d)\s*月\s*([0-3]?\d)\s*日)"
)
_CN_DATE_HANZI_RE = re.compile(
    r"(([〇零一二三四五六七八九]{4})\s*年\s*([一二三四五六七八九十]{1,3})\s*月\s*([一二三四五六七八九十]{1,3})\s*日)"
)
_CN_DIGIT_MAP: dict[str, int] = {
    "〇": 0, "零": 0, "一": 1, "二": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def _parse_cn_hanzi_int(token: str) -> int | None:
    s = (token or "").strip()
    if not s:
        return None
    if len(s) == 4 and all(ch in _CN_DIGIT_MAP for ch in s):
        return sum(_CN_DIGIT_MAP[ch] * (10 ** (3 - idx)) for idx, ch in enumerate(s))
    if s == "十":
        return 10
    if "十" in s:
        parts = s.split("十", 1)
        tens = _CN_DIGIT_MAP.get(parts[0], 1) if parts[0] else 1
        ones = _CN_DIGIT_MAP.get(parts[1], 0) if parts[1] else 0
        return tens * 10 + ones
    if len(s) == 1 and s in _CN_DIGIT_MAP:
        return _CN_DIGIT_MAP[s]
    return None


def _search_cn_date(text: str) -> tuple[str, date, int] | None:
    m_ar = _CN_DATE_ARABIC_RE.search(text)
    if m_ar:
        raw_p, y_s, mo_s, d_s = m_ar.groups()
        try:
            return raw_p.strip(), date(int(y_s), int(mo_s), int(d_s)), m_ar.start(1)
        except ValueError:
            pass
    m_hz = _CN_DATE_HANZI_RE.search(text)
    if m_hz:
        raw_p, y_s, mo_s, d_s = m_hz.groups()
        yv, mov, dv = _parse_cn_hanzi_int(y_s), _parse_cn_hanzi_int(mo_s), _parse_cn_hanzi_int(d_s)
        if yv and mov and dv:
            try:
                return raw_p.strip(), date(yv, mov, dv), m_hz.start(1)
            except ValueError:
                pass
    return None

_TIME_STAMP_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")

_CITED_DATE_LINE_RE = re.compile(
    r"(?:CAN CU|THUC HIEN|THEO CONG VAN|TAI CONG VAN|THEO QUYET DINH|TAI QUYET DINH|"
    r"THEO BIEN BAN|TAI BIEN BAN|THEO THONG BAO|TAI THONG BAO|"
    r"CONG VAN SO|QUYET DINH SO|TO TRINH SO|THONG BAO SO|BIEN BAN SO|HOP DONG SO|"
    r"NGHI DINH SO|THONG TU SO|NGHI QUYET SO|LUAT SO|VAN BAN SO|"
    r"TU NGAY|DEN NGAY|TRUOC NGAY|CHAM NHAT|HOAN THANH TRUOC|"
    r"HOM NAY|VAO HOI|VAO LUC|THOI GIAN HOP|CUOC HOP|HOP NGAY|PHIEN HOP|TO CHUC HOP|"
    r"DIEN RA NGAY|DIEN RA VAO|KIEM TRA NGAY|NGHIEM THU NGAY|KHOI CONG NGAY|BAN GIAO NGAY|"
    r"CUA CHU TICH|CUA UBND|CUA UY BAN|CUA BO|CUA THU TUONG|CUA CHINH PHU|"
    r"\bYOUR\s+REF\b|\bCONTRACT\s+DATED\b|\bAGREEMENT\s+DATED\b|\bWITH\s+REFERENCE\s+TO\b|"
    r"\bMEETING\s+HELD\b|\bHELD\s+ON\b|\bMEETING\s+ON\b|\bMEETING\s+DATE\b|"
    r"^\s*\d{1,6}(?:/\d{4})?/[A-ZĐ0-9\-\.]+\s+NG[ÀA]Y\b)",
    re.IGNORECASE,
)

_BODY_STOP_LINE_PREFIXES: tuple[str, ...] = (
    "CAN CU",
    "KINH GUI",
    "THUC HIEN",
    "THEO DE NGHI",
    "XET DE NGHI",
    "HOM NAY",
    "VAO HOI",
    "VAO LUC",
)

# Explicit signing / minutes date openings used ONLY for Biên bản / Hợp đồng / Phụ lục hợp đồng
_CONTRACT_MINUTES_DATE_LINE_RE = re.compile(
    r"(?:\bHOM\s+NAY\b|\bVAO\s+HOI\b|\bVAO\s+LUC\b|\bNGAY\s+LAP\s+BIEN\s+BAN\b|"
    r"\bNGAY\s+HOP\b|\bTHOI\s+GIAN\s*[:\-]|\bNGAY\s+KY\b|\bDUOC\s+LAP\s+VA\s+KY\b|"
    r"\bMEETING\s+DATE\b|\bDATE\s+OF\s+MEETING\b|\bSIGNED\s+ON\b|\bDATED\s+THIS\b)",
    re.IGNORECASE,
)

# Citations that MUST stay excluded even inside Biên bản / Hợp đồng / Phụ lục hợp đồng
_STRICT_CITATION_DATE_LINE_RE = re.compile(
    r"(?:CAN CU|THUC HIEN|THEO CONG VAN|TAI CONG VAN|THEO QUYET DINH|TAI QUYET DINH|"
    r"THEO BIEN BAN|TAI BIEN BAN|THEO THONG BAO|TAI THONG BAO|"
    r"CONG VAN SO|QUYET DINH SO|TO TRINH SO|THONG BAO SO|BIEN BAN SO|HOP DONG SO|"
    r"NGHI DINH SO|THONG TU SO|NGHI QUYET SO|LUAT SO|VAN BAN SO|KY NGAY|"
    r"CUA CHU TICH|CUA UBND|CUA UY BAN|CUA BO|CUA THU TUONG|CUA CHINH PHU|"
    r"\bYOUR\s+REF\b|\bWITH\s+REFERENCE\s+TO\b)",
    re.IGNORECASE,
)


def format_date_ddmmyyyy(iso_date: str | None) -> str | None:
    """Format ISO 'YYYY-MM-DD' into standard Vietnamese display 'dd/mm/yyyy'."""
    if not iso_date:
        return None
    try:
        parsed = date.fromisoformat(iso_date.strip()[:10])
        return parsed.strftime("%d/%m/%Y")
    except ValueError:
        return iso_date


def parse_user_date_input(raw_input: str | None) -> str | None:
    """Parse user-entered 'dd/mm/yyyy' or 'yyyy-mm-dd' into ISO 'YYYY-MM-DD'."""
    if not raw_input:
        return None
    cleaned = raw_input.strip()
    if not cleaned:
        return None
    try:
        return date.fromisoformat(cleaned[:10]).isoformat()
    except ValueError:
        pass
    m = re.fullmatch(r"([0-3]?\d)\s*[/\-\.]\s*([01]?\d)\s*[/\-\.]\s*((?:19|20)\d{2})", cleaned)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
        except ValueError:
            return None
    return None


def _is_excluded_date_line(ln: LineSpan) -> bool:
    up = ln.ascii_upper
    if is_signature_metadata_line(up) or is_incoming_stamp_line(up):
        return True
    if _TIME_STAMP_RE.search(ln.text):
        return True
    if _CITED_DATE_LINE_RE.search(up):
        return True
    return False


def _is_preceded_by_citation_or_meeting(line_text: str, match_start: int) -> bool:
    prefix_up = to_matching_upper(line_text[:match_start])
    if not prefix_up:
        return False
    return bool(_CITED_DATE_LINE_RE.search(prefix_up))


def _has_place_prefix(line_text: str, match_start: int) -> bool:
    before = line_text[:match_start].strip()
    return bool(before.endswith(","))


def _extract_top_right_segment(ln: LineSpan) -> tuple[LineSpan, bool]:
    """Check if `ln` (or its right-column blocks) sits in Page 1 top-right zone (`x >= 45%, y <= 38%`)."""
    if ln.page_number != 1:
        return ln, False
    pw = ln.page_width or (ln.bbox.page_width if ln.bbox else None)
    ph = ln.page_height or (ln.bbox.page_height if ln.bbox else None)
    if not pw or pw <= 0 or not ph or ph <= 0:
        return ln, False

    min_x = ISSUE_DATE_RIGHT_MIN_X_FRACTION * pw
    max_y = ISSUE_DATE_TOP_MAX_Y_FRACTION * ph

    if ln.blocks:
        right_blocks = [
            b
            for b in ln.blocks
            if b.bbox is not None
            and b.text
            and b.text.strip()
            and b.bbox.x0 >= min_x
            and b.bbox.y0 <= max_y
        ]
        if right_blocks:
            right_txt = " ".join(b.text.strip() for b in right_blocks)
            right_bb = merge_bboxes(
                [b.bbox for b in right_blocks if b.bbox is not None],
                page_width=pw,
                page_height=ph,
            )
            confs = [b.confidence for b in right_blocks if b.confidence > 0]
            right_conf = (
                round(sum(confs) / len(confs), 4)
                if confs and ln.text_source == TextSource.OCR
                else ln.ocr_confidence
            )
            seg_ln = LineSpan(
                page_number=1,
                line_index=ln.line_index,
                text=right_txt,
                ascii_upper=to_matching_upper(right_txt),
                text_source=ln.text_source,
                ocr_confidence=right_conf,
                bbox=right_bb,
                blocks=right_blocks,
                page_width=pw,
                page_height=ph,
            )
            return seg_ln, True

    if ln.bbox is not None and ln.bbox.x0 >= min_x and ln.bbox.y0 <= max_y:
        return ln, True

    return ln, False


def _collect_issue_date_candidates(layout: DocumentLayout) -> list[tuple[LineSpan, bool]]:
    """Collect header date candidates, prioritizing Page 1 top-right zone (`x >= 45%, y <= 38%`)."""
    items: list[tuple[LineSpan, bool]] = []
    seen_texts: set[tuple[int, str]] = set()

    # 1. Direct 2D scan of Page 1 blocks in top-right zone (x >= 45%, y <= 38%) before body citations
    p1_blocks = layout.page_blocks.get(1) or []
    pw, ph = layout.page_dimensions.get(1, (0.0, 0.0))
    if p1_blocks and pw > 0 and ph > 0:
        body_stop_y: float | None = None
        for ln in layout.lines:
            if ln.page_number != 1:
                continue
            if ln.ascii_upper.startswith(_BODY_STOP_LINE_PREFIXES) and ln.bbox is not None:
                body_stop_y = ln.bbox.y0
                break
        min_x = ISSUE_DATE_RIGHT_MIN_X_FRACTION * pw
        max_y = ISSUE_DATE_TOP_MAX_Y_FRACTION * ph
        if body_stop_y is not None:
            max_y = min(max_y, body_stop_y)

        vlines = group_blocks_into_visual_lines(p1_blocks, ph)
        p1_src = layout.page_sources.get(1, TextSource.PDF_TEXT)
        for v_idx, vline in enumerate(vlines):
            r_blks = [
                b
                for b in vline
                if b.bbox is not None
                and b.text
                and b.text.strip()
                and b.bbox.x0 >= min_x
                and b.bbox.y0 <= max_y
            ]
            if not r_blks:
                continue
            r_txt = " ".join(b.text.strip() for b in r_blks)
            r_up = to_matching_upper(r_txt)
            if not r_up or r_up.startswith(_BODY_STOP_LINE_PREFIXES):
                continue
            r_bb = merge_bboxes(
                [b.bbox for b in r_blks if b.bbox is not None],
                page_width=pw,
                page_height=ph,
            )
            confs = [b.confidence for b in r_blks if b.confidence > 0]
            r_conf = round(sum(confs) / len(confs), 4) if confs else None
            span = LineSpan(
                page_number=1,
                line_index=v_idx,
                text=r_txt,
                ascii_upper=r_up,
                text_source=p1_src,
                ocr_confidence=r_conf,
                bbox=r_bb,
                blocks=r_blks,
                page_width=pw,
                page_height=ph,
            )
            key = (1, r_up)
            seen_texts.add(key)
            items.append((span, True))

    # 2. Header-locked candidate lines (stopping strictly at Căn cứ / Kính gửi / cuộc họp)
    for ln in layout.number_date_lines():
        if ln.ascii_upper.startswith(_BODY_STOP_LINE_PREFIXES):
            break
        seg_ln, is_tr = _extract_top_right_segment(ln)
        key = (seg_ln.page_number, seg_ln.ascii_upper)
        if key not in seen_texts:
            seen_texts.add(key)
            items.append((seg_ln, is_tr))
        if seg_ln is not ln:
            full_key = (ln.page_number, ln.ascii_upper)
            if full_key not in seen_texts:
                seen_texts.add(full_key)
                items.append((ln, False))

    return items


def extract_issue_date(
    layout: DocumentLayout,
    scorer: ConfidenceScorer | None = None,
    *,
    allow_contract_or_minutes_date: bool = False,
) -> FieldTrace:
    """Extract issue date prioritizing Page 1 top-right zone (`x >= 45%, y <= 38%`) and excluding body/meeting dates.

    When `allow_contract_or_minutes_date=True` (used for Biên bản / Hợp đồng / Phụ lục hợp đồng),
    falls back to explicit signing/minutes date lines on Page 1 ('Hôm nay, ngày ...', 'Vào hồi ... ngày ...',
    'Ngày lập biên bản: ...', 'Ngày ký: ...') while still strictly excluding 'Căn cứ ...' and cited contract dates.
    """
    scorer = scorer or ConfidenceScorer()
    zoned_candidates = _collect_issue_date_candidates(layout)

    matched_line: LineSpan | None = None
    raw_val: str | None = None
    iso_val: str | None = None
    rule_name = "none"
    structure_conf = 0.0
    rule_conf = 0.0
    best_rank = -1

    # 1. Vietnamese textual dates: "Bắc Ninh, ngày 29 tháng 7 năm 2026" or OCR "ngàycõ5 tháng 8 năm 2025"
    for ln, is_top_right in zoned_candidates:
        if _is_excluded_date_line(ln):
            continue
        norm_ln_text = normalize_ocr_date_artifacts(ln.text)
        m = _VN_DATE_FULL_RE.search(norm_ln_text)
        if not m:
            continue
        if _is_preceded_by_citation_or_meeting(norm_ln_text, m.start(1)):
            continue
        raw_phrase, d_str, m_str, y_str = m.groups()
        try:
            parsed = date(int(y_str), int(m_str), int(d_str))
        except ValueError:
            continue
        has_place = _has_place_prefix(norm_ln_text, m.start(1))
        has_ngay = "ng" in raw_phrase.lower()[:4]
        base_rank = 3 if (has_place and has_ngay) else (2 if has_ngay else 1)
        rank = base_rank + (10 if is_top_right else 0)
        if rank > best_rank:
            best_rank = rank
            raw_val = clean_issue_date_raw(raw_phrase) or raw_phrase.strip()
            iso_val = parsed.isoformat()
            matched_line = ln
            if is_top_right:
                rule_name = "regex_vn_date_top_right_zone"
            else:
                rule_name = "regex_vn_date_full_with_place" if has_place else "regex_vn_date_full"
            structure_conf = 0.99 if (is_top_right and has_place) else (0.98 if (is_top_right or has_place) else 0.96)
            rule_conf = 0.98

    # 1b. English textual dates ("15 November 2026", "November 15, 2026", "15-Nov-2026")
    if iso_val is None:
        best_en_rank = -1
        for ln, is_top_right in zoned_candidates:
            if _is_excluded_date_line(ln):
                continue
            for rx, order_kind in (
                (_EN_DATE_DMY_RE, "dmy"),
                (_EN_DATE_MDY_RE, "mdy"),
                (_EN_DATE_LABELED_ISO_RE, "iso"),
            ):
                m_en = rx.search(ln.text)
                if not m_en:
                    continue
                if _is_preceded_by_citation_or_meeting(ln.text, m_en.start(0)):
                    continue
                try:
                    if order_kind == "dmy":
                        raw_phrase, d_str, mon_str, y_str = m_en.groups()
                        month_num = _EN_MONTHS[mon_str.lower()]
                        parsed = date(int(y_str), month_num, int(d_str))
                    elif order_kind == "mdy":
                        raw_phrase, mon_str, d_str, y_str = m_en.groups()
                        month_num = _EN_MONTHS[mon_str.lower()]
                        parsed = date(int(y_str), month_num, int(d_str))
                    else:
                        y_str, m_str, d_str = m_en.groups()
                        raw_phrase = m_en.group(0)
                        parsed = date(int(y_str), int(m_str), int(d_str))
                except (KeyError, ValueError):
                    continue
                has_date_label = bool(re.match(r"^\s*Date[d]?\s*[:\-]", ln.text, re.IGNORECASE))
                rank = (3 if has_date_label else 2) + (10 if is_top_right else 0)
                if rank > best_en_rank:
                    best_en_rank = rank
                    raw_val = re.sub(r"^\s*Date[d]?\s*[:\-]\s*", "", raw_phrase, flags=re.IGNORECASE).strip()
                    iso_val = parsed.isoformat()
                    matched_line = ln
                    rule_name = f"regex_en_date_{order_kind}"
                    structure_conf = 0.97 if (is_top_right or has_date_label) else 0.92
                    rule_conf = 0.96 if has_date_label else 0.90
                break

    # 1c. Chinese official dates in header ("2026年3月15日", "二〇二六年三月十五日")
    if iso_val is None:
        for ln, is_top_right in zoned_candidates:
            if _is_excluded_date_line(ln):
                continue
            cn_hit = _search_cn_date(ln.text)
            if cn_hit is None:
                continue
            raw_phrase, parsed, m_start = cn_hit
            if _is_preceded_by_citation_or_meeting(ln.text, m_start):
                continue
            raw_val = raw_phrase
            iso_val = parsed.isoformat()
            matched_line = ln
            rule_name = "regex_cn_date_header"
            structure_conf = 0.96 if is_top_right else 0.93
            rule_conf = 0.95
            break

    # 2. Numeric slash/dash dates in header ("29/07/2026", "29/7/2026", "ngày 29/07/2026")
    if iso_val is None:
        best_slash_rank = -1
        for ln, is_top_right in zoned_candidates:
            if _is_excluded_date_line(ln):
                continue
            # Restrict bare slash dates to top 10 lines (unless in verified top-right zone)
            if not is_top_right and ln.line_index > 10:
                continue
            norm_ln_text = normalize_ocr_date_artifacts(ln.text)
            m = _VN_DATE_SLASH_RE.search(norm_ln_text)
            if not m:
                continue
            if _is_preceded_by_citation_or_meeting(norm_ln_text, m.start(1)):
                continue
            raw_phrase, d_str, m_str, y_str = m.groups()
            try:
                parsed = date(int(y_str), int(m_str), int(d_str))
            except ValueError:
                continue
            has_place = _has_place_prefix(norm_ln_text, m.start(1))
            rank = (2 if has_place else 1) + (10 if is_top_right else 0)
            if rank > best_slash_rank:
                best_slash_rank = rank
                raw_val = clean_issue_date_raw(raw_phrase) or raw_phrase.strip()
                iso_val = parsed.isoformat()
                matched_line = ln
                rule_name = "regex_vn_date_slash_top_right" if is_top_right else "regex_vn_date_slash"
                structure_conf = 0.95 if is_top_right else (0.92 if has_place else 0.88)
                rule_conf = 0.92 if (is_top_right or has_place) else 0.86

    # 3. Fallback ONLY for Biên bản / Hợp đồng / Phụ lục hợp đồng:
    #    extract explicit signing/minutes date ("Hôm nay, ngày ...", "Vào hồi ... ngày ...", "Ngày lập biên bản: ...")
    if iso_val is None and allow_contract_or_minutes_date:
        p1_lines = [ln for ln in layout.lines if ln.page_number == 1][:60]
        for ln in p1_lines:
            up = ln.ascii_upper
            if is_signature_metadata_line(up) or is_incoming_stamp_line(up):
                continue
            if not _CONTRACT_MINUTES_DATE_LINE_RE.search(up):
                continue
            if _STRICT_CITATION_DATE_LINE_RE.search(up):
                continue
            norm_ln_text = normalize_ocr_date_artifacts(ln.text)
            for rx, kind in ((_VN_DATE_FULL_RE, "vn_full"), (_VN_DATE_SLASH_RE, "vn_slash")):
                m = rx.search(norm_ln_text)
                if not m:
                    continue
                prefix_up = to_matching_upper(norm_ln_text[: m.start(1)])
                if _STRICT_CITATION_DATE_LINE_RE.search(prefix_up):
                    continue
                raw_phrase, d_str, m_str, y_str = m.groups()
                try:
                    parsed = date(int(y_str), int(m_str), int(d_str))
                except ValueError:
                    continue
                raw_val = clean_issue_date_raw(raw_phrase) or raw_phrase.strip()
                iso_val = parsed.isoformat()
                matched_line = ln
                rule_name = (
                    "regex_vn_minutes_or_contract_date"
                    if kind == "vn_full"
                    else "regex_vn_minutes_or_contract_date_slash"
                )
                structure_conf = 0.94 if kind == "vn_full" else 0.90
                rule_conf = 0.94 if kind == "vn_full" else 0.90
                break
            if iso_val is not None:
                break

    # 4. Last-page signature-block date fallback (standard on bilingual Chinese-Vietnamese red-header letters
    #    where Page 1 has no date and the official issue date sits below the signature/seal on the last page).
    #    NEVER bypass `header_locked` on a 1-page Vietnamese administrative letter without CJK cues.
    if iso_val is None and layout.lines:
        last_page_no = max(ln.page_number for ln in layout.lines)
        tail_lines = [ln for ln in layout.lines if ln.page_number == last_page_no][-18:]
        tail_raw = "\n".join(ln.text for ln in tail_lines)
        has_cjk_tail = bool(re.search(r"[\u4e00-\u9fff]", tail_raw))
        allow_tail_fallback = (last_page_no > 1) or (not layout.header_locked) or has_cjk_tail
        if allow_tail_fallback:
            for ln in reversed(tail_lines):
                txt_clean = ln.text.strip()
                if not txt_clean or len(txt_clean) > 72:
                    continue
                if _is_excluded_date_line(ln):
                    continue
                norm_ln_text = normalize_ocr_date_artifacts(txt_clean)
                m_vn = _VN_DATE_FULL_RE.search(norm_ln_text)
                if m_vn and not _is_preceded_by_citation_or_meeting(norm_ln_text, m_vn.start(1)):
                    raw_phrase, d_str, m_str, y_str = m_vn.groups()
                    try:
                        parsed = date(int(y_str), int(m_str), int(d_str))
                        raw_val = clean_issue_date_raw(raw_phrase) or raw_phrase.strip()
                        iso_val = parsed.isoformat()
                        matched_line = ln
                        rule_name = "regex_vn_date_last_page_footer"
                        structure_conf = 0.93
                        rule_conf = 0.94
                        break
                    except ValueError:
                        pass
                cn_hit = _search_cn_date(txt_clean)
                if cn_hit is not None:
                    raw_phrase, parsed, m_start = cn_hit
                    if not _is_preceded_by_citation_or_meeting(txt_clean, m_start):
                        raw_val = raw_phrase
                        iso_val = parsed.isoformat()
                        matched_line = ln
                        rule_name = "regex_cn_date_last_page_footer"
                        structure_conf = 0.93
                        rule_conf = 0.94
                        break

    if iso_val is None or matched_line is None:
        default_src = layout.page_sources.get(1, TextSource.UNKNOWN)
        return FieldTrace(
            field_name="issue_date",
            raw_extracted_value=None,
            normalized_value=None,
            current_value=None,
            source_page=1,
            confidence_score=0.0,
            confidence_breakdown=scorer.build_breakdown(
                text_source=default_src,
                ocr_confidence=None,
                structure_confidence=0.0,
                rule_confidence=0.0,
                dictionary_fuzzy_confidence=0.0,
            ),
            extraction_method=ExtractionMethod.REGEX,
            extraction_rule="none",
            text_source=default_src,
            review_status=ReviewStatus.REVIEW_REQUIRED,
        )

    breakdown = scorer.build_breakdown(
        text_source=matched_line.text_source,
        ocr_confidence=matched_line.ocr_confidence,
        structure_confidence=structure_conf,
        rule_confidence=rule_conf,
        dictionary_fuzzy_confidence=0.95,
    )
    status = scorer.classify_confidence(breakdown.combined_confidence)

    return FieldTrace(
        field_name="issue_date",
        raw_extracted_value=raw_val,
        normalized_value=iso_val,
        current_value=iso_val,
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
                "normalized": iso_val,
                "count": 1,
                "sources": [matched_line.text_source.value],
                "max_ocr_conf": breakdown.ocr_confidence,
            }
        ],
    )
